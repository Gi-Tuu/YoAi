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

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from yai_core import build_spec
from yai_core.batteries.filesystem import filesystem_capabilities, filesystem_gate
from yai_core.governance import ToolGovernance

DEFAULT_WORKSPACE = Path(__file__).resolve().parents[1] / "workspace"

# 写工具的作用域：相对根目录的前缀。空串=整个根目录，这里明确限定子目录。
WRITE_PREFIXES: tuple[str, ...] = ()


def web_search(q: str, size: int = 5) -> str:
    """联网搜索（可配置多源聚合），返回带来源元信息的标题/链接/摘要 JSON。

    q 是查询词；size 是结果条数（1-20）。默认使用 Tavily Keyless，可在设置里配置
    SearXNG / Serper / Brave / Exa 等来源；结果会做 URL 去重、RRF 融合与轻量重排，
    相关度过低时自动改写查询重试一次。适合查资料、找链接、核实事实。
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

        q 是查询词；size 是结果条数（1-20）。默认使用 Tavily Keyless，可在设置里配置
        SearXNG / Serper / Brave / Exa 等来源；结果会做 URL 去重、RRF 融合与轻量重排，
        相关度过低时自动改写查询重试一次。适合查资料、找链接、核实事实。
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
                       data_dir: str | Path | None = None) -> list[Any]:
    """构建文件+联网工具 specs。root 是文件根目录，缺省 DEFAULT_WORKSPACE；
    data_dir 用于读取用户的搜索配置（缺省时按环境/默认数据目录）。"""
    root = Path(root or DEFAULT_WORKSPACE).resolve()
    root.mkdir(parents=True, exist_ok=True)

    specs: list[Any] = []

    # 文件工具：Core 电池 + 写作用域闸。
    # 用户选择"读全根目录、写限白名单子目录"——白名单子目录即根目录下各一级子目录，
    # 用 filesystem_gate 的前缀机制表达：写前缀取根目录下已存在/允许的子目录名。
    # 默认给 "workspace/" 这一层（与根同名是为了兼容把 root 设成项目根的用法）。
    write_prefixes = WRITE_PREFIXES or tuple(
        p.name + "/" for p in root.iterdir() if p.is_dir()
    )
    # 若根目录还没有子目录，给一个明确的默认写区，避免"白名单为空=拒绝一切写"。
    if not write_prefixes:
        (root / "notes").mkdir(exist_ok=True)
        write_prefixes = ("notes/",)

    # 读操作不挂 gate：file_read/list 受 filesystem 自身的 root + 符号链接防护约束，
    # Core 的 filesystem_gate 禁止空串前缀（会把"整个根目录"变成歧义），
    # 用户选的是"读全根目录"，所以读工具零额外 gate。
    write_gate = filesystem_gate(prefixes=write_prefixes, write=True)

    for fn in filesystem_capabilities(root):
        spec = build_spec(fn)
        if fn.__name__ in ("file_create", "file_patch"):
            spec = replace(spec, governance=ToolGovernance(gate=write_gate))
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
