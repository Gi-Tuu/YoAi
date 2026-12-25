"""通用 MCP 搜索源接入：把任意 MCP server 的某个工具映射为一个搜索来源。

不做厂商专用适配：只通过「server 连接配置 + 工具名 + 参数模板 + 结果字段路径」声明式接入。
- 支持直接内嵌 stdio (command/args/env) 或 http (url/headers) 配置，
  也支持用 ``server`` 字段引用 ``<data_dir>/mcp/servers.json`` 中已配置好的 server 名；
- 复用长连接（专用后台事件循环线程持有 client，配置指纹变化时自动重连）；
- 结果提取支持 structuredContent 或 content text 内的 JSON，按 results_path / fields
  映射 title/url/snippet/published_at，未显式配置时自动探测含 url 的结果数组。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

_LOOP: asyncio.AbstractEventLoop | None = None
_LOOP_LOCK = threading.RLock()
_LOOP_READY = threading.Event()
# key -> (config_fingerprint, client, server_label)
_CLIENTS: dict[str, tuple[str, Any, str]] = {}


def _mcp_loop() -> asyncio.AbstractEventLoop:
    global _LOOP
    with _LOOP_LOCK:
        if _LOOP is not None and _LOOP.is_running():
            return _LOOP
        _LOOP_READY.clear()

        def _run() -> None:
            global _LOOP
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            _LOOP = loop
            _LOOP_READY.set()
            loop.run_forever()

        t = threading.Thread(target=_run, name="yoai-search-mcp", daemon=True)
        t.start()
        _LOOP_READY.wait(timeout=5)
        assert _LOOP is not None
        return _LOOP


def _run_on_loop(coro: Any, timeout: float) -> Any:
    loop = _mcp_loop()
    fut = asyncio.run_coroutine_threadsafe(coro, loop)
    return fut.result(timeout=max(3.0, timeout + 5.0))


def _load_mcp_server_ref(data_dir: Path | str | None, server_name: str) -> dict[str, Any] | None:
    """从 <data_dir>/mcp/servers.json 读取已配置的 server（兼容数组/字典两种格式）。"""
    if not server_name:
        return None
    base = Path(data_dir) if data_dir else None
    if base is None:
        from yoai.web_search import default_data_dir
        base = default_data_dir()
    p = base / "mcp" / "servers.json"
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = raw.get("servers") if isinstance(raw, dict) else raw
    if isinstance(items, dict):
        for k, v in items.items():
            if k == server_name and isinstance(v, dict):
                return dict(v)
        return None
    if isinstance(items, list):
        for v in items:
            if isinstance(v, dict) and str(v.get("name") or v.get("id") or "") == server_name:
                return dict(v)
    return None


def resolve_mcp_connection(entry: dict[str, Any], data_dir: Path | str | None = None) -> dict[str, Any]:
    """合并引用 server 与内嵌字段，得到 (transport, name, command, args, url, headers, env)。"""
    data_dir = data_dir or entry.get("data_dir")
    ref = _load_mcp_server_ref(data_dir, str(entry.get("server") or "").strip())
    merged: dict[str, Any] = dict(ref or {})
    for k in ("transport", "command", "args", "url", "headers", "env"):
        if entry.get(k) is not None and entry.get(k) != "" and entry.get(k) != {} and entry.get(k) != []:
            merged[k] = entry[k]
    label = str(entry.get("id") or entry.get("name") or entry.get("server") or "mcp").strip()
    url = str(merged.get("url") or "").strip()
    transport = str(merged.get("transport") or ("http" if url else "stdio")).strip().lower()
    return {
        "name": label,
        "transport": "http" if transport in ("http", "streamable_http", "sse") else "stdio",
        "command": str(merged.get("command") or "").strip(),
        "args": [str(a) for a in (merged.get("args") or [])],
        "url": url,
        "headers": {str(k): str(v) for k, v in (merged.get("headers") or {}).items()},
        "env": {str(k): str(v) for k, v in (merged.get("env") or {}).items()},
    }


async def _get_client_async(cache_key: str, fp: str, conn: dict[str, Any], timeout: float):
    from yoai.mcp.client import McpClient
    from yoai.mcp.http_client import McpHttpClient

    cached = _CLIENTS.get(cache_key)
    if cached is not None:
        old_fp, client, _label = cached
        if old_fp == fp:
            return client
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            pass
        _CLIENTS.pop(cache_key, None)

    label = conn["name"]
    if conn["transport"] == "http":
        client = McpHttpClient(label, conn["url"], headers=conn["headers"], timeout=timeout)
    else:
        client = McpClient(
            label, conn["command"], conn["args"],
            env=conn["env"], timeout=timeout,
        )
    await client.start()
    _CLIENTS[cache_key] = (fp, client, label)
    return client


def _extract_items_from_json(data: Any, results_path: str) -> list[Any] | None:
    from yoai.web_search import _lookup_json_path, _MISSING

    if results_path:
        val = _lookup_json_path(data, results_path)
        if isinstance(val, list):
            return val
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        # 自动寻找值里含 url 字段最多的列表（兼容 results/data.items/web.results 等常见结构）
        best: list[Any] = []

        def _walk(node: Any, depth: int = 0) -> None:
            nonlocal best
            if depth > 5:
                return
            if isinstance(node, list):
                hits = [x for x in node if isinstance(x, dict) and str(x.get("url") or x.get("link") or "").startswith(("http://", "https://"))]
                if len(hits) > len(best):
                    best = node
                for x in node[:3]:
                    if isinstance(x, dict):
                        _walk(x, depth + 1)
            elif isinstance(node, dict):
                for v in node.values():
                    if isinstance(v, (dict, list)):
                        _walk(v, depth + 1)

        _walk(data)
        return best if best else None
    return None


def parse_mcp_search_payload(result: dict[str, Any], *, results_path: str = "",
                             fields: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """把 MCP tools/call 返回解析为统一的结果列表。"""
    from yoai.web_search import _lookup_json_path, _value_text

    fields = fields or {}
    raw_data: Any = None
    sc = result.get("structuredContent")
    if isinstance(sc, (dict, list)) and sc:
        raw_data = sc
    if raw_data is None:
        blocks = result.get("content") or []
        texts = []
        for b in blocks:
            if isinstance(b, dict) and b.get("type") == "text":
                texts.append(str(b.get("text") or ""))
        joined = "\n".join(t for t in texts if t.strip()).strip()
        if not joined:
            raise RuntimeError("MCP 搜索返回为空内容")
        try:
            raw_data = json.loads(joined)
        except ValueError:
            # 有些 MCP 把 JSON 包在 ```json ... ``` 代码块里
            m = re.search(r"```(?:json)?\s*([\s\S]*?)```", joined)
            if m:
                try:
                    raw_data = json.loads(m.group(1).strip())
                except ValueError:
                    raw_data = None
            if raw_data is None:
                raise RuntimeError(f"MCP 搜索返回非 JSON 文本：{joined[:120]}")

    items = _extract_items_from_json(raw_data, results_path)
    if not items:
        raise RuntimeError("MCP 搜索返回中未找到结果列表（可配置 results_path）")

    title_k = fields.get("title") or "title"
    url_k = fields.get("url") or "url"
    snippet_k = fields.get("snippet") or fields.get("content") or ""
    date_k = fields.get("published_at") or ""

    out: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        title = _value_text(_lookup_json_path(it, title_k)) or _value_text(_lookup_json_path(it, "name"))
        url = _value_text(_lookup_json_path(it, url_k)) or _value_text(_lookup_json_path(it, "link"))
        if not url.lower().startswith(("http://", "https://")):
            continue
        snippet = ""
        if snippet_k:
            snippet = _value_text(_lookup_json_path(it, snippet_k))
        if not snippet:
            for cand in ("snippet", "description", "summary", "content", "text"):
                snippet = _value_text(_lookup_json_path(it, cand))
                if snippet:
                    break
        published = _value_text(_lookup_json_path(it, date_k)) if date_k else (
            _value_text(_lookup_json_path(it, "published_at")) or _value_text(_lookup_json_path(it, "publishedDate"))
        )
        out.append({
            "title": title[:300],
            "url": url,
            "snippet": snippet[:1200],
            "published_at": published[:60],
        })
    return out


def call_mcp_search(entry: dict[str, Any], query: str, size: int, cfg: dict[str, Any],
                    timeout: float, data_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """同步执行一个通用 MCP 搜索源（供 web_search 线程池调用）。"""
    tool_name = str(entry.get("tool_name") or "").strip()
    if not tool_name:
        raise RuntimeError(f"MCP 搜索源 {entry.get('id')} 未配置 tool_name")

    lang = str(cfg.get("language") or "auto")
    if lang == "auto":
        from yoai.web_search import _looks_chinese
        lang = "zh-CN" if _looks_chinese(query) else "en"

    args_tpl = entry.get("args_template")
    if not isinstance(args_tpl, dict) or not args_tpl:
        q_arg = str(entry.get("query_arg") or "query")
        s_arg = str(entry.get("size_arg") or "max_results")
        args_tpl = {q_arg: "{query}", s_arg: "{size}"}

    from yoai.web_search import _render_search_template, _expand_env_refs
    args = _render_search_template(args_tpl, {"query": query, "size": size, "language": lang})
    # env 占位 ${VAR}
    args_json = json.dumps(args, ensure_ascii=False)
    args = json.loads(_expand_env_refs(args_json))

    conn = resolve_mcp_connection(entry, data_dir=data_dir)
    if conn["transport"] == "http" and not conn["url"]:
        raise RuntimeError(f"MCP 搜索源 {entry.get('id')} 缺少 url（或引用不存在的 server）")
    if conn["transport"] == "stdio" and not conn["command"]:
        raise RuntimeError(f"MCP 搜索源 {entry.get('id')} 缺少 command（或引用不存在的 server）")

    fp = json.dumps(conn, sort_keys=True, ensure_ascii=False)
    cache_key = f"mcp_search:{entry.get('id') or conn['name']}"

    async def _invoke():
        client = await _get_client_async(cache_key, fp, conn, timeout)
        return await client.call_tool(tool_name, args if isinstance(args, dict) else {"query": query})

    result = _run_on_loop(_invoke(), timeout)
    if isinstance(result, dict) and result.get("isError"):
        raise RuntimeError(f"MCP 搜索工具报错：{str(result)[:160]}")
    return parse_mcp_search_payload(
        result if isinstance(result, dict) else {},
        results_path=str(entry.get("results_path") or ""),
        fields=entry.get("fields") if isinstance(entry.get("fields"), dict) else {},
    )[: max(1, min(20, int(size)))]
