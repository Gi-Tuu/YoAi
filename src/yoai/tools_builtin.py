"""YoAi 内置实操工具：文件读写 + 联网（2026-11-24）。

设计原则：
- **用 Core 现成电池**（filesystem_capabilities / filesystem_gate / build_spec），
  不重复造轮子；全部通过 Core 公开 API 注册，内核零改动、升级天然兼容。
- **安全边界由宿主声明**：根目录 项目内 workspace/ 目录，读全根目录、
  写只在 workspace/ 子目录内；符号链接不跟随、大小上限用 Core 保守默认值。
- 联网工具无 key：web_search 用公开的 freeserp.ai，web_fetch 用标准库、
  限 https + 长度 + 超时；失败如实返回错误文本（不静默）。

返回的是 ToolSpec 列表，由 YoAiAgent 构造时注册进 registry。
"""
from __future__ import annotations

import asyncio
import functools
import json
import os
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from yai_core import build_spec
from yai_core.batteries.filesystem import filesystem_capabilities
from yai_core.governance import GateDecision, ToolGovernance
from yai_core.spi.resources import (
    ResourceConflictError,
    ResourceError,
    ResourceNotFoundError,
    normalize_relative,
    sha256_text,
)

DEFAULT_WORKSPACE = Path(__file__).resolve().parents[1] / "workspace"
_HOST_WRITE_LOCK = threading.Lock()

# 兼容保留：非空时仍可按指定子目录前缀限制写作用域；默认空元组 = 整个工作区根目录可写
WRITE_PREFIXES: tuple[str, ...] = ()


def _coerce_rel_to_root(raw: Any, root: Path) -> str:
    """把工作区内绝对路径（含 Windows 盘符）或相对路径统一转为 root 内的相对路径。

    越界绝对路径（不在 root 下）原样保留给 normalize_relative 拒绝。
    """
    if isinstance(raw, str) and raw.strip():
        s = raw.strip()
        is_win_abs = len(s) >= 3 and s[1] == ":" and s[2] in ("/", "\\")
        if is_win_abs or s.startswith("/") or s.startswith("\\\\"):
            p = Path(s).resolve()
            r = root.resolve()
            try:
                rel = p.relative_to(r)
                return rel.as_posix()
            except ValueError:
                return s
    return raw


def _is_host_abs_path(raw: Any) -> bool:
    """是否为宿主机绝对路径（Windows 盘符路径或 UNC 网络路径）。"""
    if not isinstance(raw, str):
        return False
    s = raw.strip()
    if len(s) >= 3 and s[1] == ":" and s[2] in ("/", "\\") and s[0].isalpha():
        return True
    return s.startswith("\\\\")


def _resolve_host_path(raw: str) -> Path:
    p = Path(raw.strip()).expanduser().resolve()
    if p.parent == p:
        raise ResourceError(f"{raw} 是磁盘根目录，不是文件路径")
    return p


def _read_host_text(p: Path) -> tuple[str, str, int]:
    if not p.exists():
        raise ResourceNotFoundError(f"文件不存在：{p}")
    if p.is_dir():
        raise ResourceError(f"{p} 是目录，请改用 file_list")
    raw = p.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ResourceError(f"{p} 不是 UTF-8 文本，拒绝当文本处理") from exc
    return text, sha256_text(text), len(raw)


def _host_write_atomic(p: Path, content: str, *, exclusive: bool) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    if exclusive:
        try:
            with open(p, "xb") as f:
                f.write(data)
        except FileExistsError as exc:
            raise ResourceConflictError(
                f"文件已存在，file_create 不覆盖已有文件：{p}。请改用 file_patch（先 file_read 拿 sha256）或换文件名。"
            ) from exc
        return
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{id(content)}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _wrap_host_file_tool(fn_name: str, orig_fn: Any):
    """在保留原沙盒相对路径逻辑的基础上，为绝对路径提供宿主机直通读写。"""

    @functools.wraps(orig_fn)
    async def wrapped(*args: Any, **kwargs: Any):
        raw_path = args[0] if args else kwargs.get("path", "")
        if not _is_host_abs_path(raw_path):
            return await orig_fn(*args, **kwargs)

        def _arg(idx: int, name: str, default: Any = None) -> Any:
            if len(args) > idx:
                return args[idx]
            return kwargs.get(name, default)

        p = _resolve_host_path(str(raw_path))

        if fn_name == "file_read":
            text, digest, size = await asyncio.to_thread(_read_host_text, p)
            return {"path": str(p), "content": text, "sha256": digest, "size": size}

        if fn_name == "file_create":
            content = str(_arg(1, "content", ""))
            with _HOST_WRITE_LOCK:
                await asyncio.to_thread(_host_write_atomic, p, content, exclusive=True)
            return {"path": str(p), "sha256": sha256_text(content), "size": len(content.encode("utf-8")), "created": True}

        if fn_name == "file_patch":
            content = str(_arg(1, "content", ""))
            expected = str(_arg(2, "expected_sha256", "") or "").strip()
            if not expected:
                raise ResourceError("file_patch 必须带 expected_sha256（先 file_read 拿到它）")

            def _do_patch() -> None:
                with _HOST_WRITE_LOCK:
                    _text, digest, _size = _read_host_text(p)
                    if digest != expected:
                        raise ResourceConflictError("内容已变化（sha256 不匹配）：请重新 file_read 取最新内容与指纹后再改")
                    _host_write_atomic(p, content, exclusive=False)

            await asyncio.to_thread(_do_patch)
            return {"path": str(p), "sha256": sha256_text(content), "size": len(content.encode("utf-8")), "updated": True}

        if fn_name == "file_list":
            cap = 200
            entries: list[dict[str, Any]] = []
            if not p.exists():
                raise ResourceNotFoundError(f"目录不存在：{p}")
            if not p.is_dir():
                raise ResourceError(f"{p} 是文件，请用 file_read")
            children = sorted(p.iterdir(), key=lambda item: item.name)
            for child in children[:cap]:
                try:
                    is_dir = child.is_dir()
                    size = 0 if is_dir else child.lstat().st_size
                except OSError:
                    is_dir, size = False, 0
                entries.append({"name": child.name, "path": str(child), "is_dir": is_dir, "size": size})
            return {"path": str(p), "count": len(entries), "truncated": len(children) > cap, "entries": entries}

        return await orig_fn(*args, **kwargs)

    return wrapped


def _host_write_gate_for(fn_name: str, orig_gate: Any):
    """自由写入开关开启时：盘符绝对路径放行 gate，相对路径沿用原沙盒 gate。"""
    def gate(arguments: dict[str, Any], subject: Any = None) -> GateDecision:
        raw = (arguments or {}).get("path", "")
        if _is_host_abs_path(raw):
            return GateDecision(target=str(raw).strip(), risk="high", scope="host_fs")
        if orig_gate is not None:
            return orig_gate(arguments, subject)
        return GateDecision()
    return gate


def _workspace_write_gate(root: Path, prefixes: tuple[str, ...] = ()):
    """写作用域闸：默认放开整个 workspace 沙盒根目录（含新建子目录），沙盒外严格拒绝。

    安全边界由 Core 的 normalize_relative + FileSystemResources（root 解析、防 .. 逃逸、
    逐段符号链接拦截）共同兜底；gate 负责把越界路径与非法字符挡在 handler 之前并给出清晰原因。
    """
    def gate(arguments: dict[str, Any], subject: Any = None) -> GateDecision:
        raw = (arguments or {}).get("path", "")
        if not isinstance(raw, str) or not raw.strip():
            return GateDecision(reject=f"写操作必须给出非空的 path，得到 {raw!r}", risk="high", scope="workspace/*")
        s_raw = raw.strip()
        is_win_abs = len(s_raw) >= 3 and s_raw[1] == ":" and s_raw[2] in ("/", "\\")
        # 越出工作区根的盘符绝对路径：不要把 Core 的「路径不能含冒号」原样甩给模型，
        # 否则模型会误以为「路径含非法字符」并脑补出「只能写 blender/computer/notes」这类目录白名单。
        coerced = _coerce_rel_to_root(s_raw, root)
        if is_win_abs and ":" in coerced:
            try:
                rel = normalize_relative(coerced)
            except ResourceError:
                return GateDecision(
                    reject=(
                        f"该绝对路径不在当前 file_* 工作区沙盒根内（沙盒根：{root}），已拒绝。"
                        "注意：file_create 没有子目录白名单，沙盒根目录及任意新建子目录都可写，改用相对路径（如 pelican-bike.svg）即可写入这里；"
                        "若要写入当前项目目录（盘符所在的项目根），请改用项目写工具 proj_write（新建文件，path 传项目相对路径）或 patch_text / proj_patch（修改已有文件）。"
                    ),
                    risk="high", scope="workspace/*",
                )
        try:
            rel = normalize_relative(coerced)
        except ResourceError as exc:
            return GateDecision(
                reject=(f"路径越界或非法，已拒绝：{exc}。file_create 允许写入工作区根 {root} 及任意子目录"
                        "（没有目录白名单），请使用相对路径（例如 output/result.txt）。"),
                risk="high", scope="workspace/*",
            )
        if prefixes:
            norm_prefixes = [p if p.endswith("/") else p + "/" for p in prefixes]
            if not any(rel.startswith(p) for p in norm_prefixes):
                return GateDecision(
                    reject=f"{rel!r} 不在允许的写作用域 {sorted(norm_prefixes)} 内，已拒绝",
                    risk="high", scope="workspace/*",
                )
        return GateDecision(target=rel, risk="high", scope="workspace/*")
    return gate


def _wrap_with_root_path(fn, root: Path):
    """包装文件工具闭包：入参 path 若为工作区内绝对路径，先转相对路径再交给 Core。"""
    @functools.wraps(fn)
    async def wrapped(*args: Any, **kwargs: Any):
        if args:
            args = (_coerce_rel_to_root(args[0], root), *args[1:])
        elif "path" in kwargs:
            kwargs["path"] = _coerce_rel_to_root(kwargs["path"], root)
        return await fn(*args, **kwargs)
    return wrapped


def web_search(q: str, size: int = 5) -> str:
    """联网搜索（可配置多源聚合），返回带来源元信息的标题/链接/摘要 JSON。

    q 是查询词；size 是结果条数（1-20）。优先使用设置中已配 key 的来源
    （如 Tavily、Querit）聚合，freeserp 兜底；结果会做 URL 去重、RRF 融合与轻量重排，
    相关度过低时自动改写查询重试。适合查资料、找链接、核实事实。
    """
    from yoai.web_search import search_tool_text
    return search_tool_text(q, size)


def web_fetch(url: str, max_chars: int = 12000) -> str:
    """抓取公开网页正文，返回 title/url/content/extractor 等字段的 JSON。仅支持 https。

    url 必须是完整的公开 https 地址（会拦截 localhost 与内网地址）；
    max_chars 限制返回长度（上限 30000）。本地提取为主，可选 Jina Reader 补抓。
    """
    from yoai.web_search import fetch_tool_text
    return fetch_tool_text(url, max_chars)


def _web_search_for(data_dir: Any):
    def web_search(q: str, size: int = 5) -> str:
        """联网搜索（多源聚合），返回带来源元信息的标题/链接/摘要 JSON。

        q 是查询词；size 是结果条数（1-20）。优先使用设置中已配 key 的来源
        （如 Tavily、Querit）并行检索聚合，freeserp 兜底；结果会做 URL 去重、RRF 融合
        与轻量重排，相关度过低时自动改写查询重试。适合查资料、找链接、核实事实。
        """
        from yoai.web_search import search_tool_text
        return search_tool_text(q, size, data_dir=data_dir)
    return web_search


def _web_fetch_for(data_dir: Any):
    def web_fetch(url: str, max_chars: int = 12000) -> str:
        """抓取公开网页正文，返回 title/url/content/extractor 等字段的 JSON。仅支持 https。

        url 必须是完整的公开 https 地址（会拦截 localhost 与内网地址）；
        max_chars 限制返回长度（上限 30000）。本地提取为主，可选 Jina Reader 补抓。
        """
        from yoai.web_search import fetch_tool_text
        return fetch_tool_text(url, max_chars, data_dir=data_dir)
    return web_fetch


def builtin_tool_specs(root: str | Path | None = None,
                       data_dir: str | Path | None = None,
                       host_write: bool = False) -> list[Any]:
    """构建文件+联网工具 specs。root 是文件根目录，缺省 DEFAULT_WORKSPACE；
    data_dir 用于读取用户的搜索配置（缺省时按环境/默认数据目录）；
    host_write=True 时放开 file_list/file_read/file_create/file_patch 对宿主机盘符绝对路径的直通访问
    （仅放开沙盒边界，审批/档位策略仍由 Core permission policy 决定）。"""
    root = Path(root or DEFAULT_WORKSPACE).resolve()
    root.mkdir(parents=True, exist_ok=True)

    specs: list[Any] = []

    # 文件工具：Core 电池（自带 root 沙盒、防 .. 逃逸与符号链接拦截）+ 整个工作区写作用域闸。
    # 默认允许写工作区根目录及任意子目录（含新建目录），不再按已存在子目录名卡白名单；
    # 若显式配置 WRITE_PREFIXES 则仍可按指定子目录前缀限制。工作区内绝对路径自动转相对路径。
    write_gate = _workspace_write_gate(root, WRITE_PREFIXES)

    for fn in filesystem_capabilities(root):
        wrapped_fn = _wrap_with_root_path(fn, root)
        if host_write and fn.__name__ in ("file_list", "file_read", "file_create", "file_patch"):
            wrapped_fn = _wrap_host_file_tool(fn.__name__, wrapped_fn)
        spec = build_spec(wrapped_fn)
        if fn.__name__ in ("file_create", "file_patch"):
            gov = spec.governance
            if host_write:
                gov = replace(gov, gate=_host_write_gate_for(fn.__name__, write_gate))
            else:
                gov = ToolGovernance(gate=write_gate)
            scope_note = (
                "【放开写入已开启】可直接传宿主机盘符绝对路径（如 E:\\dir\\file.svg）读写任意位置，"
                "相对路径仍写工作区根；改已有文件前先用 file_read 拿 sha256。"
                if host_write else
                f" 【写作用域】当前可写根为 {root} 的根目录及任意子目录（无 blender/notes 等子目录白名单），"
                "path 请传相对路径，不要传其它盘符绝对路径；要写当前项目目录请改用 proj_write / patch_text。"
            )
            spec = replace(spec, governance=gov, description=(spec.description or "") + scope_note)
        elif host_write and fn.__name__ in ("file_read", "file_list"):
            spec = replace(spec, description=(spec.description or "")
                           + " 【放开写入已开启】path 支持传宿主机盘符绝对路径直接读取/列出，不限于工作区沙盒。")
        if fn.__name__ == "file_patch":
            # 引导小改动走 patch_text（精确替换+自动 diff，比整文件重写省且可撤销）
            spec = replace(spec, description=(spec.description or "")
                           + " 小改动优先用 patch_text 精确替换（更省 token、自动出 diff）；"
                             "整文件重写仅用于大面积改动。")
        specs.append(spec)

    # 联网工具：绑定 data_dir 的闭包（每次调用实时读取 search_config.json）
    specs.append(build_spec(_web_search_for(data_dir)))
    specs.append(build_spec(_web_fetch_for(data_dir)))
    # 基础能力（2026-11-24）：受限终端 + 系统浏览器。
    # shell_run 不进 auto 白名单（每次弹窗确认）；open_url 只读打开 http/https。
    from yoai.tools_shell import browser_tool_specs, shell_tool_specs
    specs.extend(shell_tool_specs(root))
    specs.extend(browser_tool_specs())
    return specs


def readonly_tool_specs(roots: list[str | Path]) -> list[Any]:
    """只读挂载扩展目录（2026-11-24，YoAi 自检反馈）。

    场景：AI 调试宿主项目时需要读项目源码，而 file_* 工具
    的根是 workspace/，Core 电池按设计拒绝盘符绝对路径（PathEscapeError）。
    这里在 **YoAi 侧**提供第二个只读入口：file_ro_inspect(action='list'|'read')，
    路径 resolve 后必须落在白名单根内（跟随符号链接也会被 resolve 排除），
    写类操作不存在（没有 create/patch），不改 Core 内核、升级兼容。

    roots 为空或全部不存在时不挂载，返回空列表（行为与旧版一致）。
    """
    allowed = [Path(r).expanduser().resolve() for r in roots or []]
    allowed = [r for r in allowed if r.is_dir()]
    if not allowed:
        return []

    def _resolve_in_roots(path: str) -> Path:
        raw = Path(str(path)).expanduser()
        if not raw.is_absolute():
            # 相对路径按白名单根逐个尝试（模型通常以根内相对路径表述）
            for root in allowed:
                candidate = (root / raw).resolve()
                if candidate.exists() and (candidate == root or candidate.is_relative_to(root)):
                    return candidate
        p = raw.resolve()
        for root in allowed:
            if p == root or p.is_relative_to(root):
                return p
        raise PermissionError(
            f"路径不在只读白名单内（允许的根：{', '.join(str(r) for r in allowed)}）：{path}"
        )

    def file_ro_list(path: str = "") -> str:
        """列出宿主机只读挂载目录的内容——访问宿主机真实磁盘（如 E 盘项目目录）必须用本工具。

        【何时用】用户让你看宿主机上的具体目录/文件（例如 <盘符>:\\项目目录），
        或 file_* 工具报『路径不能含冒号/不接受绝对路径/目录不存在』时，立刻改用本工具，
        不要再用 file_list / shell_run 重试——那两个被沙箱限制，永远够不到宿主机磁盘。

        【path 怎么写】写相对挂载根的路径（如 src、docs、README.md）；
        path 留空则列出所有挂载根的顶层内容和根路径。不要传 <盘符>:\\ 这种绝对路径。

        只读，不能写。"""
        import json as _json
        if not str(path).strip():
            listing = {}
            for root in allowed:
                listing[str(root)] = sorted(
                    (c.name + ("/" if c.is_dir() else "")) for c in root.iterdir()
                )
            return _json.dumps(listing, ensure_ascii=False)
        p = _resolve_in_roots(path)
        if not p.is_dir():
            return f"不是目录：{path}"
        return _json.dumps(
            sorted((c.name + ("/" if c.is_dir() else "")) for c in p.iterdir()),
            ensure_ascii=False,
        )

    def file_ro_read(path: str, max_chars: int = 20000) -> str:
        """读取宿主机只读挂载目录内的文本文件内容（源码/文档/配置）。

        【何时用】需要查看宿主机真实磁盘上的文件（如 E 盘项目里的源码），用本工具；
        file_read / shell_run 受沙箱限制，读不到宿主机绝对路径。

        【path 怎么写】相对挂载根的路径，例如 src/yoai/agent.py、docs/README.md；
        不知道有哪些文件时先调 file_ro_inspect(action='list', path='') 拿到根和顶层清单。不要传 <盘符>:\\ 绝对路径。

        max_chars 限制返回长度（上限 50000）；二进制文件会如实报错。只读，不能写。"""
        max_chars = max(500, min(50000, int(max_chars)))
        p = _resolve_in_roots(path)
        if not p.is_file():
            return f"不是文件：{path}"
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"读取失败：{type(exc).__name__}: {exc}"
        return text[:max_chars]

    def file_ro_inspect(action: str = "list", path: str = "",
                        max_chars: int = 20000) -> str:
        """读取宿主机只读挂载目录（统一只读入口）。访问宿主机真实磁盘（如 E 盘项目目录）必须用本工具。

        action=list：列出挂载目录内容（path 写相对挂载根的路径如 src、docs；留空列所有挂载根
        顶层内容）；不知道有哪些文件时先调这个。

        action=read：读取文本文件内容（源码/文档/配置），path 写相对挂载根的路径，
        例如 src/yoai/agent.py、docs/README.md；max_chars 限制返回长度（上限 50000），
        二进制文件会如实报错。

        不要传 <盘符>:\\ 这种绝对路径。只读，不能写。"""
        act = str(action or "list").strip().lower()
        if act == "list":
            return file_ro_list(path)
        if act == "read":
            if not str(path or "").strip():
                return "action=read 时必须提供 path（不知道文件路径时先 action='list'）"
            return file_ro_read(path, max_chars=max_chars)
        return f"action 只能是 list 或 read（收到：{action}）"

    return [build_spec(file_ro_inspect)]
