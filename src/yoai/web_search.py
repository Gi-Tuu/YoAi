"""联网搜索与正文提取内核（纯标准库，2026-12-20）。

目标：把单一 freeserp 源升级成可配置的多源搜索栈，同时对模型保持同一个
web_search / web_fetch 工具接口。

- provider 抽象：Tavily（默认 keyless，填 key 自动升级）、自建 SearXNG
  （配置 URL 后优先）、Serper / Brave / Exa（填 key 启用）、freeserp 兜底；
- 多源聚合：并发请求 → URL 归一化去重 → 域名上限 → RRF 排名融合 →
  轻量词面重排；不取交集，避免不同索引互相抵消；
- 查询改写：结果为空或相关度过低时做一次确定性改写重试；
- 来源元信息：只在 provider 真实返回时标注 published_at，绝不编造日期；
- web_fetch：本地正文提取为主，可选 Jina Reader 补抓（明确告警会外发链接），
  并拦截 localhost / 内网 / 保留地址，防止 SSRF。
"""
from __future__ import annotations

import concurrent.futures
import html
from html.parser import HTMLParser
import ipaddress
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from yoai.model_config import mask_key
from yoai.search_filter import (
    filter_fetch_content,
    filter_provider_results,
    normalize_blocked_domains,
)
from yoai.security import wrap_untrusted

_log = logging.getLogger(__name__)

DEFAULT_PROVIDER_TIMEOUT = 12.0
DEFAULT_FETCH_TIMEOUT = 30.0
JINA_FALLBACK_THRESHOLD = 500
DEFAULT_RELEVANCE_THRESHOLD = 0.6
_UA = "Mozilla/5.0 (compatible; YoAi/1.0; +https://github.com/Gi-Tuu/YoAi)"

# ---- 配置 ----------------------------------------------------------------

_DEFAULTS: dict[str, Any] = {
    "tavily_enabled": True,
    "duckduckgo_enabled": True,
    "tavily_api_key": "",
    "searxng_url": "",
    "serper_api_key": "",
    "brave_api_key": "",
    "exa_api_key": "",
    "querit_api_key": "",
    "custom_providers": [],
    "mcp_search_sources": [],
    "jina_mode": "off",          # off | fallback | always
    "jina_api_key": "",
    "language": "auto",          # auto | zh-CN | en
    "safety_filter_enabled": True,
    "blocked_domains": [],
}

_KEY_FIELDS = ("tavily_api_key", "serper_api_key", "brave_api_key",
               "exa_api_key", "querit_api_key", "jina_api_key")
_URL_FIELDS = ("searxng_url",)
_SENSITIVE_HEADER = re.compile(r"(auth|token|key|secret|cookie|password)", re.I)
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _mask_header_value(value: str) -> str:
    text = str(value or "")
    if not text or "${" in text:
        return text
    return mask_key(text)


def _mask_custom_provider(provider: dict[str, Any]) -> dict[str, Any]:
    out = dict(provider)
    headers = provider.get("headers") if isinstance(provider.get("headers"), dict) else {}
    out["headers"] = {
        str(k): (_mask_header_value(str(v)) if _SENSITIVE_HEADER.search(str(k)) else str(v))
        for k, v in headers.items()
    }
    return out


def _normalize_custom_providers(raw: Any, *, strict: bool = False,
                                existing: list[dict[str, Any]] | None = None
                                ) -> list[dict[str, Any]]:
    """校验并归一化通用 REST 搜索源；支持占位符 {query}/{size}/{language}。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        if strict:
            raise ValueError("custom_providers 需要是数组")
        return []
    existing_by_id = {
        str(item.get("id")): item for item in (existing or []) if isinstance(item, dict)
    }
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            if strict:
                raise ValueError(f"custom_providers[{idx}] 需要是对象")
            continue
        raw_id = str(item.get("id") or "").strip().lower()
        pid = re.sub(r"[^a-z0-9_-]+", "_", raw_id).strip("_")
        if not pid:
            if strict:
                raise ValueError(f"custom_providers[{idx}] 缺少 id（仅限字母、数字、_、-）")
            pid = f"provider_{idx + 1}"
        while pid in seen:
            pid = f"{pid}_{idx + 1}"
        seen.add(pid)
        url = str(item.get("url") or "").strip()
        if strict and (not url or not re.match(r"^https?://[^\s/]+", url, re.I)):
            raise ValueError(f"自定义搜索源 {pid} 的 url 需要是 http(s) 地址")
        if url and not re.match(r"^https?://[^\s/]+", url, re.I):
            if strict:
                raise ValueError(f"自定义搜索源 {pid} 的 url 需要是 http(s) 地址")
            continue
        method = str(item.get("method") or "POST").strip().upper()
        if method not in ("GET", "POST"):
            if strict:
                raise ValueError(f"自定义搜索源 {pid} 的 method 只支持 GET / POST")
            method = "POST"
        headers_raw = item.get("headers") or {}
        if not isinstance(headers_raw, dict):
            if strict:
                raise ValueError(f"自定义搜索源 {pid} 的 headers 需要是对象")
            headers_raw = {}
        old_headers = {}
        old = existing_by_id.get(pid)
        if isinstance(old, dict) and isinstance(old.get("headers"), dict):
            old_headers = {str(k): str(v) for k, v in old["headers"].items()}
        headers: dict[str, str] = {}
        for hk, hv in headers_raw.items():
            hk_text, hv_text = str(hk), str(hv)
            if hv_text and "*" in hv_text and _SENSITIVE_HEADER.search(hk_text):
                if hv_text == mask_key(old_headers.get(hk_text, "")):
                    headers[hk_text] = old_headers[hk_text]
                    continue
            headers[hk_text] = hv_text
        params = item.get("params") or {}
        if not isinstance(params, dict):
            if strict:
                raise ValueError(f"自定义搜索源 {pid} 的 params 需要是对象")
            params = {}
        fields_raw = item.get("fields") or {}
        if not isinstance(fields_raw, dict):
            if strict:
                raise ValueError(f"自定义搜索源 {pid} 的 fields 需要是对象")
            fields_raw = {}
        fields = {str(k): str(v) for k, v in fields_raw.items() if str(v).strip()}
        entry: dict[str, Any] = {
            "id": pid,
            "name": str(item.get("name") or pid).strip() or pid,
            "enabled": bool(item.get("enabled", True)),
            "url": url,
            "method": method,
            "headers": headers,
            "params": params,
            "body": item.get("body") if "body" in item else {},
            "results_path": str(item.get("results_path") or "results").strip() or "results",
            "fields": fields,
        }
        out.append(entry)
    return out


def _normalize_mcp_search_sources(raw: Any, *, strict: bool = False,
                                  existing: list[dict[str, Any]] | None = None
                                  ) -> list[dict[str, Any]]:
    """归一化通用 MCP 搜索源配置；敏感 headers 支持脱敏回填保留。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        if strict:
            raise ValueError("mcp_search_sources 需要是数组")
        return []
    existing_by_id = {str(p.get("id")): p for p in (existing or []) if isinstance(p, dict)}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            if strict:
                raise ValueError(f"mcp_search_sources[{idx}] 需要是对象")
            continue
        raw_id = str(item.get("id") or item.get("name") or "").strip().lower()
        pid = re.sub(r"[^a-z0-9_-]+", "_", raw_id).strip("_")
        if not pid:
            if strict:
                raise ValueError(f"mcp_search_sources[{idx}] 缺少 id")
            pid = f"mcp_{idx + 1}"
        while pid in seen:
            pid = f"{pid}_{idx + 1}"
        seen.add(pid)
        tool_name = str(item.get("tool_name") or "").strip()
        if strict and not tool_name:
            raise ValueError(f"MCP 搜索源 {pid} 需要指定 tool_name（该 MCP server 的搜索工具名）")
        url = str(item.get("url") or "").strip()
        if url and not re.match(r"^https?://[^\s/]+", url, re.I):
            if strict:
                raise ValueError(f"MCP 搜索源 {pid} 的 url 需要是 http(s) 地址")
            continue
        headers_raw = item.get("headers") or {}
        if not isinstance(headers_raw, dict):
            headers_raw = {}
        old = existing_by_id.get(pid) or {}
        old_headers = old.get("headers") if isinstance(old.get("headers"), dict) else {}
        headers: dict[str, str] = {}
        for hk, hv in headers_raw.items():
            hk_text, hv_text = str(hk), str(hv)
            if hv_text and "*" in hv_text and _SENSITIVE_HEADER.search(hk_text):
                if hv_text == mask_key(str(old_headers.get(hk_text, ""))):
                    headers[hk_text] = str(old_headers[hk_text])
                    continue
            headers[hk_text] = hv_text
        args_tpl = item.get("args_template")
        if args_tpl is not None and not isinstance(args_tpl, dict):
            if strict:
                raise ValueError(f"MCP 搜索源 {pid} 的 args_template 需要是对象")
            args_tpl = None
        fields = item.get("fields") if isinstance(item.get("fields"), dict) else {}
        out.append({
            "id": pid,
            "name": str(item.get("name") or pid).strip() or pid,
            "enabled": bool(item.get("enabled", True)),
            "server": str(item.get("server") or "").strip(),
            "transport": str(item.get("transport") or ("http" if url else "stdio")).strip().lower(),
            "command": str(item.get("command") or "").strip(),
            "args": [str(a) for a in (item.get("args") or [])],
            "url": url,
            "headers": headers,
            "env": {str(k): str(v) for k, v in (item.get("env") or {}).items()},
            "tool_name": tool_name,
            "args_template": args_tpl or {},
            "results_path": str(item.get("results_path") or "").strip(),
            "fields": {str(k): str(v) for k, v in fields.items() if str(v).strip()},
        })
    return out


def default_data_dir() -> Path:
    env = os.environ.get("YOAI_DATA_DIR", "").strip()
    if env:
        return Path(env)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "output"
    return Path(__file__).resolve().parents[2] / "output"


def _normalize_url_setting(url: str, field: str) -> str:
    value = str(url or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{field} 需要是 http(s) 地址")
    return value.rstrip("/")


def _normalize_language(value: Any) -> str:
    text = str(value or "auto").strip()
    low = text.lower()
    if low in ("", "auto"):
        return "auto"
    if low.startswith("zh"):
        return "zh-CN"
    if low.startswith("en"):
        return "en"
    return "auto"


class SearchConfig:
    """<data_dir>/search_config.json 的读写与脱敏视图。"""

    def __init__(self, data_dir: Path | str | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.path = self.data_dir / "search_config.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _raw(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _normalized(self, raw: dict[str, Any]) -> dict[str, Any]:
        cfg: dict[str, Any] = dict(_DEFAULTS)
        cfg["tavily_enabled"] = bool(raw.get("tavily_enabled", True))
        cfg["duckduckgo_enabled"] = bool(raw.get("duckduckgo_enabled", True))
        cfg["language"] = _normalize_language(raw.get("language", "auto"))
        for key in _KEY_FIELDS:
            cfg[key] = str(raw.get(key, "") or "").strip()
        searx = str(raw.get("searxng_url", "") or "").strip()
        if searx:
            try:
                searx = _normalize_url_setting(searx, "searxng_url")
            except ValueError:
                searx = ""
        cfg["searxng_url"] = searx
        mode = str(raw.get("jina_mode", "off") or "off").strip().lower()
        if mode not in ("off", "fallback", "always"):
            mode = "off"
        cfg["jina_mode"] = mode
        cfg["custom_providers"] = _normalize_custom_providers(
            raw.get("custom_providers"), strict=False, existing=cfg.get("custom_providers"))
        cfg["mcp_search_sources"] = _normalize_mcp_search_sources(
            raw.get("mcp_search_sources"), strict=False, existing=cfg.get("mcp_search_sources"))
        cfg["safety_filter_enabled"] = bool(raw.get("safety_filter_enabled", True))
        cfg["blocked_domains"] = normalize_blocked_domains(raw.get("blocked_domains"))
        return cfg

    def load(self) -> dict[str, Any]:
        return self._normalized(self._raw())

    def merge(self, patch: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
        """把草稿 patch 合并进已保存配置（脱敏 key 视作未修改），不落盘。"""
        current = dict(base if isinstance(base, dict) else self.load())
        raw_patch = patch if isinstance(patch, dict) else {}
        if "tavily_enabled" in raw_patch:
            current["tavily_enabled"] = bool(raw_patch.get("tavily_enabled"))
        if "duckduckgo_enabled" in raw_patch:
            current["duckduckgo_enabled"] = bool(raw_patch.get("duckduckgo_enabled"))
        if "language" in raw_patch:
            current["language"] = _normalize_language(raw_patch.get("language"))
        for key in _KEY_FIELDS:
            if key not in raw_patch:
                continue
            value = str(raw_patch.get(key) or "").strip()
            # 前端回传脱敏值（****）时视为未修改，保留原 key
            if value and "*" in value and value == mask_key(current.get(key, "")):
                continue
            current[key] = value
        if "searxng_url" in raw_patch:
            current["searxng_url"] = _normalize_url_setting(
                str(raw_patch.get("searxng_url") or ""), "searxng_url")
        if "jina_mode" in raw_patch:
            mode = str(raw_patch.get("jina_mode") or "off").strip().lower()
            if mode not in ("off", "fallback", "always"):
                raise ValueError("jina_mode 只能是 off / fallback / always")
            current["jina_mode"] = mode
        if "custom_providers" in raw_patch:
            current["custom_providers"] = _normalize_custom_providers(
                raw_patch.get("custom_providers"), strict=True,
                existing=current.get("custom_providers"))
        if "mcp_search_sources" in raw_patch:
            current["mcp_search_sources"] = _normalize_mcp_search_sources(
                raw_patch.get("mcp_search_sources"), strict=True,
                existing=current.get("mcp_search_sources"))
        if "safety_filter_enabled" in raw_patch:
            current["safety_filter_enabled"] = bool(raw_patch.get("safety_filter_enabled"))
        if "blocked_domains" in raw_patch:
            current["blocked_domains"] = normalize_blocked_domains(raw_patch.get("blocked_domains"))
        return self._normalized(current)

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        with _CONFIG_LOCK:
            current = self.merge(patch)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            tmp.replace(self.path)
            return current

    def resolve_key(self, field: str, incoming: str) -> str:
        """测试接口：前端传空/脱敏值时还原为已保存 key。"""
        value = str(incoming or "").strip()
        saved = self.load().get(field, "")
        if not value or ("*" in value and value == mask_key(saved)):
            return str(saved)
        return value

    def view(self) -> dict[str, Any]:
        cfg = self.load()
        out: dict[str, Any] = dict(cfg)
        for key in _KEY_FIELDS:
            real = cfg.get(key, "")
            out[key] = mask_key(real)
            out[f"{key}_set"] = bool(real)
        out["custom_providers"] = [
            _mask_custom_provider(item) for item in cfg.get("custom_providers") or []
        ]
        providers: list[dict[str, Any]] = []
        for item in cfg.get("custom_providers") or []:
            if not item.get("enabled", True):
                continue
            providers.append({
                "id": f"custom:{item['id']}", "label": f"{item.get('name') or item['id']}（自定义）",
                "configured": True, "priority": len(providers) + 1,
                "note": "通用 REST 搜索源",
            })
        masked_mcp = []
        for item in cfg.get("mcp_search_sources") or []:
            masked_mcp.append(_mask_custom_provider(item))
            if not item.get("enabled", True):
                continue
            providers.append({
                "id": f"mcp:{item['id']}", "label": f"{item.get('name') or item['id']}（MCP）",
                "configured": True, "priority": len(providers) + 1,
                "note": f"通用 MCP 工具 {item.get('tool_name') or 'search'}",
            })
        out["mcp_search_sources"] = masked_mcp
        if cfg["searxng_url"]:
            providers.append({"id": "searxng", "label": "SearXNG（自建）",
                              "configured": True, "priority": len(providers) + 1})
        for pid, label, field in (
            ("serper", "Serper.dev", "serper_api_key"),
            ("brave", "Brave Search", "brave_api_key"),
            ("exa", "Exa（语义）", "exa_api_key"),
            ("querit", "Querit.ai（多语言）", "querit_api_key"),
        ):
            if cfg.get(field):
                providers.append({"id": pid, "label": label,
                                  "configured": True, "priority": len(providers) + 1})
        if cfg["tavily_enabled"]:
            keyed = bool(cfg["tavily_api_key"])
            providers.append({
                "id": "tavily", "label": "Tavily（有 key）" if keyed else "Tavily Keyless",
                "configured": True, "priority": len(providers) + 1,
                "note": "已使用 API Key 额度" if keyed else "免 Key 限速模式；填 key 后自动升级到 1000 credits/月",
            })
        if cfg["duckduckgo_enabled"]:
            providers.append({
                "id": "duckduckgo", "label": "DuckDuckGo（免Key）",
                "configured": True, "priority": len(providers) + 1,
                "note": "免 Key 公共网页搜索源；触发反爬限速会自动冷却换源",
            })
        providers.append({"id": "freeserp", "label": "freeserp（兜底）",
                          "configured": True, "priority": len(providers) + 1,
                          "note": "仅在其他来源全部失败或零结果时启用"})
        out["providers"] = providers
        return out


_CONFIG_LOCK = threading.RLock()


# ---- 通用 HTTP ------------------------------------------------------------

def _http_json_value(url: str, *, method: str = "GET", headers: dict[str, str] | None = None,
                     payload: Any = None, timeout: float = 12.0) -> Any:
    """发 HTTP 请求并解析 JSON，允许对象或数组作为顶层结果。"""
    hdrs = {"User-Agent": _UA, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2_000_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(400).decode("utf-8", errors="replace")
        except (OSError, UnicodeError) as read_exc:
            _log.debug("http error body read failed: %s", read_exc)
        raise RuntimeError(f"HTTP {exc.code} {body.strip()[:200]}") from exc
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"返回非 JSON：{raw[:120]}") from exc
    return parsed


def _http_json(url: str, *, method: str = "GET", headers: dict[str, str] | None = None,
               payload: Any = None, timeout: float = 12.0) -> dict[str, Any]:
    parsed = _http_json_value(url, method=method, headers=headers,
                              payload=payload, timeout=timeout)
    if not isinstance(parsed, dict):
        raise RuntimeError("返回 JSON 不是对象")
    return parsed


def _expand_env_refs(value: str) -> str:
    return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), m.group(0)), str(value))


def _render_search_template(value: Any, mapping: dict[str, Any]) -> Any:
    """递归替换 {query}/{size}/{language}；不把用户输入当 Python 格式串执行。"""
    if isinstance(value, str):
        # 整个字段就是占位符时保留原类型（例如 size 仍是数字）。
        for key, replacement in mapping.items():
            if value == "{" + key + "}":
                return replacement
        out = value
        for key, replacement in mapping.items():
            out = out.replace("{" + key + "}", str(replacement))
        return out
    if isinstance(value, list):
        return [_render_search_template(v, mapping) for v in value]
    if isinstance(value, dict):
        return {
            _render_search_template(k, mapping) if isinstance(k, str) else k:
                _render_search_template(v, mapping)
            for k, v in value.items()
        }
    return value


_MISSING = object()


def _lookup_json_path(data: Any, path: str) -> Any:
    """按 data.items.0.title 或 data[0].title 取值；缺失返回 _MISSING。"""
    text = str(path or "").strip()
    if text in ("", "$"):
        return data
    if text.startswith("$."):
        text = text[2:]
    elif text.startswith("$"):
        text = text[1:]
    tokens = [p for p in re.split(r"[.\[\]]+", text) if p]
    cur = data
    for token in tokens:
        if isinstance(cur, dict) and token in cur:
            cur = cur[token]
        elif isinstance(cur, list) and token.isdigit() and int(token) < len(cur):
            cur = cur[int(token)]
        else:
            return _MISSING
    return cur


def _value_text(value: Any) -> str:
    if value is _MISSING or value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        return " ".join(_value_text(v) for v in value if _value_text(v))
    return ""


def _provider_custom(pid: str, query: str, size: int, cfg: dict[str, Any],
                     timeout: float) -> list[dict[str, Any]]:
    entry = next((p for p in cfg.get("custom_providers") or []
                  if isinstance(p, dict) and p.get("id") == pid), None)
    if not entry:
        raise RuntimeError(f"自定义搜索源 {pid} 不存在")
    if not entry.get("enabled", True):
        raise RuntimeError(f"自定义搜索源 {pid} 已停用")
    lang = str(cfg.get("language") or "auto")
    if lang == "auto":
        lang = "zh-CN" if _looks_chinese(query) else "en"
    mapping = {"query": query, "size": size, "language": lang}
    url_mapping = {"query": urllib.parse.quote_plus(query), "size": size,
                   "language": urllib.parse.quote_plus(lang)}
    url = str(_render_search_template(entry.get("url") or "", url_mapping)).strip()
    if not re.match(r"^https?://", url, re.I):
        raise RuntimeError(f"自定义搜索源 {pid} 的 url 无效")
    method = str(entry.get("method") or "POST").upper()
    headers = {
        str(k): _expand_env_refs(str(_render_search_template(v, mapping)))
        for k, v in (entry.get("headers") or {}).items()
    }
    params = _render_search_template(entry.get("params") or {}, mapping)
    if not isinstance(params, dict):
        raise RuntimeError(f"自定义搜索源 {pid} 的 params 需要是对象")
    if params:
        if any("?" in str(k) for k in params):
            raise RuntimeError(f"自定义搜索源 {pid} 的 params 键名不能包含 ?")
        query_string = urllib.parse.urlencode(params, doseq=True)
        url += ("&" if "?" in url else "?") + query_string
    if method == "GET":
        data = _http_json_value(url, method="GET", headers=headers, timeout=timeout)
    else:
        body = _render_search_template(entry.get("body") or {}, mapping)
        data = _http_json_value(url, method="POST", headers=headers,
                                payload=body, timeout=timeout)
    results_path = str(entry.get("results_path") or "results")
    raw = _lookup_json_path(data, results_path)
    if raw is _MISSING:
        raise RuntimeError(f"自定义搜索源 {pid} 的结果路径未找到：{results_path}")
    if isinstance(raw, dict):
        raise RuntimeError(f"自定义搜索源 {pid} 的结果路径未指向数组：{results_path}")
    if not isinstance(raw, list):
        raise RuntimeError(f"自定义搜索源 {pid} 的结果路径未指向数组：{results_path}")

    fields = entry.get("fields") if isinstance(entry.get("fields"), dict) else {}

    def pick(item: dict[str, Any], role: str, aliases: tuple[str, ...]) -> str:
        configured = str(fields.get(role) or "").strip()
        paths = (configured,) if configured else aliases
        for path in paths:
            value = _lookup_json_path(item, path)
            text = _value_text(value)
            if text:
                return text
        return ""

    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = pick(item, "title", ("title", "name"))
        page_url = pick(item, "url", ("url", "link", "href"))
        if not page_url:
            continue
        out.append({
            "title": title,
            "url": page_url,
            "snippet": pick(item, "snippet", ("snippet", "content", "description", "summary"))[:1200],
            "published_at": pick(item, "published_at",
                                 ("published_at", "publishedAt", "date", "datePublished", "page_age")),
        })
    return out


def _language_hints(query: str, configured: str) -> tuple[str, str]:
    """返回 (hl, gl)；用于 Serper 等支持地区参数的 provider。"""
    lang = configured
    if lang == "auto":
        lang = "zh-CN" if _looks_chinese(query) else "en"
    if lang == "zh-CN":
        return "zh-cn", "cn"
    return "en", "us"


def _looks_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


# ---- provider 适配器 ------------------------------------------------------

def _provider_tavily(query: str, size: int, cfg: dict[str, Any],
                     timeout: float) -> list[dict[str, Any]]:
    headers: dict[str, str] = {}
    key = str(cfg.get("tavily_api_key") or "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    else:
        headers["X-Tavily-Access-Mode"] = "keyless"
    data = _http_json(
        "https://api.tavily.com/search", method="POST", headers=headers,
        payload={"query": query, "max_results": size, "search_depth": "basic"},
        timeout=timeout,
    )
    out = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        out.append({
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "snippet": str(item.get("content") or item.get("snippet") or "").strip(),
            "published_at": str(item.get("published_date") or item.get("published_at") or "").strip(),
        })
    return out


def _provider_searxng(query: str, size: int, cfg: dict[str, Any],
                      timeout: float) -> list[dict[str, Any]]:
    base = str(cfg.get("searxng_url") or "").rstrip("/")
    lang = cfg.get("language") or "auto"
    if lang == "auto":
        lang = "zh-CN" if _looks_chinese(query) else "en"
    params = urllib.parse.urlencode({
        "q": query, "format": "json", "language": lang, "safesearch": 1,
    })
    data = _http_json(f"{base}/search?{params}", timeout=timeout)
    out = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        out.append({
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "snippet": str(item.get("content") or item.get("snippet") or "").strip(),
            "published_at": str(item.get("publishedDate") or item.get("published_date") or "").strip(),
        })
    return out


def _provider_serper(query: str, size: int, cfg: dict[str, Any],
                     timeout: float) -> list[dict[str, Any]]:
    hl, gl = _language_hints(query, str(cfg.get("language") or "auto"))
    data = _http_json(
        "https://google.serper.dev/search", method="POST",
        headers={"X-API-KEY": str(cfg.get("serper_api_key") or "")},
        payload={"q": query, "num": size, "hl": hl, "gl": gl},
        timeout=timeout,
    )
    out = []
    for item in data.get("organic") or []:
        if not isinstance(item, dict):
            continue
        out.append({
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("link") or item.get("url") or "").strip(),
            "snippet": str(item.get("snippet") or "").strip(),
            "published_at": str(item.get("date") or "").strip(),
        })
    return out


def _provider_brave(query: str, size: int, cfg: dict[str, Any],
                    timeout: float) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"q": query, "count": size})
    data = _http_json(
        f"https://api.search.brave.com/res/v1/web/search?{params}",
        headers={"X-Subscription-Token": str(cfg.get("brave_api_key") or "")},
        timeout=timeout,
    )
    out = []
    web = data.get("web") if isinstance(data.get("web"), dict) else {}
    for item in web.get("results") or []:
        if not isinstance(item, dict):
            continue
        out.append({
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "snippet": str(item.get("description") or "").strip(),
            "published_at": str(item.get("page_age") or item.get("age") or "").strip(),
        })
    return out


def _provider_exa(query: str, size: int, cfg: dict[str, Any],
                  timeout: float) -> list[dict[str, Any]]:
    data = _http_json(
        "https://api.exa.ai/search", method="POST",
        headers={"x-api-key": str(cfg.get("exa_api_key") or "")},
        payload={"query": query, "numResults": size,
                 "contents": {"text": {"maxCharacters": 400}}},
        timeout=timeout,
    )
    out = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        snippet = str(item.get("text") or "").strip()
        if not snippet:
            highlights = item.get("highlights")
            if isinstance(highlights, list):
                snippet = " ".join(str(h) for h in highlights if h)
        out.append({
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "snippet": snippet[:600],
            "published_at": str(item.get("publishedDate") or item.get("published_date") or "").strip(),
        })
    return out


def _provider_querit(query: str, size: int, cfg: dict[str, Any],
                     timeout: float) -> list[dict[str, Any]]:
    key = str(cfg.get("querit_api_key") or "")
    data = _http_json(
        "https://api.querit.ai/v1/search", method="POST",
        headers={"Authorization": f"Bearer {key}"},
        payload={"query": query, "count": size, "highlights": True},
        timeout=timeout,
    )
    code = data.get("error_code")
    if code not in (None, 200):
        raise RuntimeError(str(data.get("error_msg") or f"Querit error_code={code}"))
    raw = (data.get("results") or {}).get("result") or []
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        snippet = str(item.get("snippet") or "").strip()
        highlights = item.get("highlights")
        if isinstance(highlights, list):
            extra = " ".join(str(h).strip() for h in highlights if str(h).strip())
            if len(extra) > len(snippet):
                snippet = extra
        out.append({
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "snippet": snippet[:1200],
            "published_at": str(item.get("page_age") or "").strip(),
        })
    return out


def _provider_freeserp(query: str, size: int, cfg: dict[str, Any],
                       timeout: float) -> list[dict[str, Any]]:
    url = "https://freeserp.ai/api.php?" + urllib.parse.urlencode(
        {"index": "web", "q": query, "size": size})
    data = _http_json(url, timeout=timeout)
    if not bool(data.get("ok", True)):
        raise RuntimeError(str(data.get("error") or data.get("message") or "freeserp 返回失败"))
    raw = data.get("results") or data.get("data") or []
    if isinstance(raw, dict):
        raw = raw.get("results") or []
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        out.append({
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "snippet": str(item.get("snippet") or item.get("description") or "").strip(),
            "published_at": str(item.get("date") or item.get("published_at") or "").strip(),
        })
    return out


class _DuckDuckGoHtmlParser(HTMLParser):
    """解析 DuckDuckGo lite / html 两种结果页结构，不依赖第三方库。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict[str, str]] = []
        self._mode = ""          # "title" | "snippet" | ""
        self._end_tag = ""
        self._depth = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = dict(attrs or [])
        classes = (ad.get("class") or "").split()
        if self._mode:
            if tag == self._end_tag:
                self._depth += 1
            return
        if tag == "a" and ({"result__a", "result-link"} & set(classes)):
            self._mode = "title"
            self._end_tag = "a"
            self._depth = 1
            self._buf = []
            url = _unwrap_ddg_href(ad.get("href") or "")
            self.items.append({"title": "", "url": url, "snippet": "", "published_at": ""})
        elif (tag == "td" and "result-snippet" in classes) or (tag == "a" and "result__snippet" in classes):
            if self.items and not self.items[-1]["snippet"]:
                self._mode = "snippet"
                self._end_tag = tag
                self._depth = 1
                self._buf = []

    def handle_endtag(self, tag: str) -> None:
        if not self._mode or tag != self._end_tag:
            return
        self._depth -= 1
        if self._depth > 0:
            return
        text = " ".join("".join(self._buf).split()).strip()
        if self._mode == "title" and self.items:
            self.items[-1]["title"] = text
        elif self._mode == "snippet" and self.items:
            self.items[-1]["snippet"] = text
        self._mode = ""
        self._buf = []

    def handle_data(self, data: str) -> None:
        if self._mode:
            self._buf.append(data)


def _unwrap_ddg_href(href: str) -> str:
    raw = html.unescape(str(href or "").strip())
    if not raw:
        return ""
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(raw).query)
    if qs.get("uddg"):
        raw = qs["uddg"][0]
    if raw.startswith("//"):
        raw = "https:" + raw
    return raw if raw.startswith(("http://", "https://")) else ""


def parse_duckduckgo_html(page_html: str, size: int) -> list[dict[str, str]]:
    parser = _DuckDuckGoHtmlParser()
    parser.feed(str(page_html or ""))
    out: list[dict[str, str]] = []
    for it in parser.items:
        if it.get("url") and (it.get("title") or it.get("snippet")):
            out.append(it)
        if len(out) >= max(1, int(size or 5)):
            break
    return out


_DDG_STATE_LOCK = threading.RLock()
_DDG_LAST_TS = [0.0]
_DDG_COOKIE_JAR = None  # 懒初始化 CookieJar
_DDG_OPENER = None      # 带 CookieJar 的 opener（默认走环境代理）


def _ddg_throttle() -> None:
    raw = os.environ.get("YOAI_DDG_MIN_INTERVAL_S", "").strip()
    try:
        gap = float(raw) if raw else 2.0
    except ValueError:
        gap = 2.0
    with _DDG_STATE_LOCK:
        now = time.time()
        wait = _DDG_LAST_TS[0] + max(0.0, gap) - now
        if wait > 0:
            time.sleep(wait)
        _DDG_LAST_TS[0] = time.time()


def _ddg_get_opener():
    global _DDG_COOKIE_JAR, _DDG_OPENER
    with _DDG_STATE_LOCK:
        if _DDG_OPENER is None:
            import http.cookiejar
            _DDG_COOKIE_JAR = http.cookiejar.CookieJar()
            _DDG_OPENER = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(_DDG_COOKIE_JAR)
            )
        return _DDG_OPENER


def _ddg_http_page(url: str, data: bytes | None, timeout: float) -> tuple[int, str]:
    _ddg_throttle()
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET", headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    try:
        with _ddg_get_opener().open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            page = resp.read(2_000_000).decode("utf-8", errors="replace")
            return status, page
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} DuckDuckGo 请求失败") from exc


def _provider_duckduckgo(query: str, size: int, cfg: dict[str, Any],
                         timeout: float) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"q": query}
    if str(cfg.get("language") or "") == "en":
        params["kl"] = "us-en"
    # lite POST 为主；遇 202 反爬页带 Cookie 换 GET 重试一次；仍拦截则报 429 走冷却换源
    attempts = [
        ("https://lite.duckduckgo.com/lite/", urllib.parse.urlencode(params).encode("utf-8")),
        ("https://lite.duckduckgo.com/lite/?" + urllib.parse.urlencode(params), None),
    ]
    last_status = 0
    last_page = ""
    for idx, (url, body) in enumerate(attempts):
        status, page = _ddg_http_page(url, body, timeout)
        items = parse_duckduckgo_html(page, size)
        if items:
            return items
        last_status, last_page = status, page
        low = page.lower()
        blocked = (status == 202 or "anomaly-modal__title" in page or "challenge-form" in page
                   or "bots used duckduckgo" in low or "verify you are human" in low)
        if blocked and idx + 1 < len(attempts):
            time.sleep(1.2)
            continue
        if not blocked:
            return []
    raise RuntimeError(
        f"HTTP 429 rate_limit ddg_challenge: DuckDuckGo 出口 IP 触发反爬验证（status={last_status}），已自动换源/稍后重试"
    )


def _provider_mcp(pid: str, query: str, size: int, cfg: dict[str, Any],
                  timeout: float) -> list[dict[str, Any]]:
    entry = next((p for p in cfg.get("mcp_search_sources") or []
                  if isinstance(p, dict) and p.get("id") == pid), None)
    if not entry:
        raise RuntimeError(f"MCP 搜索源 {pid} 不存在")
    if not entry.get("enabled", True):
        raise RuntimeError(f"MCP 搜索源 {pid} 已停用")
    from yoai.search_mcp import call_mcp_search
    return call_mcp_search(entry, query, size, cfg, timeout, data_dir=cfg.get("_data_dir"))


_PROVIDERS: dict[str, Callable[[str, int, dict[str, Any], float], list[dict[str, Any]]]] = {
    "searxng": _provider_searxng,
    "serper": _provider_serper,
    "brave": _provider_brave,
    "exa": _provider_exa,
    "querit": _provider_querit,
    "tavily": _provider_tavily,
    "duckduckgo": _provider_duckduckgo,
    "freeserp": _provider_freeserp,
}


def _selected_providers(cfg: dict[str, Any]) -> list[str]:
    selected: list[str] = []
    for item in cfg.get("custom_providers") or []:
        if isinstance(item, dict) and item.get("enabled", True) and item.get("id"):
            selected.append(f"custom:{item['id']}")
    for item in cfg.get("mcp_search_sources") or []:
        if isinstance(item, dict) and item.get("enabled", True) and item.get("id") and item.get("tool_name"):
            selected.append(f"mcp:{item['id']}")
    if cfg.get("searxng_url"):
        selected.append("searxng")
    if cfg.get("serper_api_key"):
        selected.append("serper")
    if cfg.get("brave_api_key"):
        selected.append("brave")
    if cfg.get("exa_api_key"):
        selected.append("exa")
    if cfg.get("querit_api_key"):
        selected.append("querit")
    if cfg.get("tavily_enabled", True):
        selected.append("tavily")
    if cfg.get("duckduckgo_enabled", True):
        selected.append("duckduckgo")
    return selected


# ---- 查询改写、去重与融合 -------------------------------------------------

_REWRITE_PREFIXES = (
    "请问一下", "请问", "请帮我", "帮我", "帮忙", "麻烦", "我想知道", "想知道",
    "告诉我", "查一下", "帮我查一下", "搜索一下", "搜一下", "给我找",
)
_REWRITE_SUFFIXES = (
    "是什么", "什么意思", "怎么理解", "是怎么回事", "怎么回事", "怎么样", "如何",
    "吗", "呢", "啊", "呀",
)


def rewrite_query(query: str) -> str:
    """确定性轻量改写：去掉口语填充与句末疑问词，保留核心检索词。"""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return ""
    original = q
    changed = True
    while changed:
        changed = False
        for prefix in sorted(_REWRITE_PREFIXES, key=len, reverse=True):
            if q.startswith(prefix) and len(q) > len(prefix) + 1:
                q = q[len(prefix):].lstrip(" ，,：:")
                changed = True
                break
    q = q.strip(" ？?。.!！")
    for suffix in sorted(_REWRITE_SUFFIXES, key=len, reverse=True):
        if q.endswith(suffix) and len(q) > len(suffix) + 1:
            q = q[:-len(suffix)].rstrip(" ？?。.!！")
            break
    q = re.sub(r"\s+", " ", q).strip()
    return q if q and q != original else ""


def emphasize_query(query: str) -> str:
    """把查询的首个实体词加引号，帮助泛化型引擎锁住品牌/专名。"""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q or '"' in q or "“" in q or "”" in q:
        return ""
    parts = q.split()
    if len(parts) < 2:
        return ""
    head = parts[0].strip("，,。；;：:")
    if len(head) < 2 or not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", head):
        return ""
    return f'"{head}" ' + " ".join(parts[1:])


def query_variants(query: str) -> list[str]:
    """按成本从低到高生成去重后的检索式候选。"""
    base = re.sub(r"\s+", " ", str(query or "")).strip()
    if not base:
        return []
    out: list[str] = []

    def add(value: str) -> None:
        value = re.sub(r"\s+", " ", value or "").strip()
        if value and value not in out:
            out.append(value)

    add(base)
    rewritten = rewrite_query(base)
    add(rewritten)
    add(emphasize_query(base))
    add(emphasize_query(rewritten))
    return out


_STOPWORDS = {
    "the", "a", "an", "of", "for", "to", "in", "on", "and", "or", "is", "are",
    "what", "how", "why", "who", "when", "where", "please", "tell", "me",
    "的", "了", "和", "与", "及", "在", "是", "有", "个", "怎么", "如何",
    "什么", "为什么", "哪些", "一下", "帮我", "请问",
}


def _tokens(text: str) -> set[str]:
    low = (text or "").lower()
    toks: set[str] = set()
    for word in re.findall(r"[a-z0-9][a-z0-9._-]{1,}", low):
        if word not in _STOPWORDS:
            toks.add(word)
    for run in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(run) == 1:
            toks.add(run)
            continue
        for i in range(len(run) - 1):
            bg = run[i:i + 2]
            if bg not in _STOPWORDS:
                toks.add(bg)
        if len(run) <= 4:
            toks.add(run)
    return toks


def _relevance(query: str, item: dict[str, Any]) -> float:
    q_toks = _tokens(query)
    if not q_toks:
        return 0.0
    hay = f"{item.get('title', '')} {item.get('snippet', '')}".lower()
    if not hay.strip():
        return 0.0
    matched = sum(1 for t in q_toks if t in hay)
    score = matched / len(q_toks)
    compact_q = re.sub(r"\s+", "", query.lower())
    if len(compact_q) >= 2 and compact_q in re.sub(r"\s+", "", hay):
        score = min(1.0, score + 0.15)
    return score


def _normalize_result_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return str(url or "").strip()
    if not parsed.scheme or not parsed.netloc:
        return str(url or "").strip()
    scheme = parsed.scheme.lower()
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"/+", "/", parsed.path or "/")
    if path != "/":
        path = path.rstrip("/")
    # 去掉常见跟踪参数，保留查询语义；参数排序稳定
    drop = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
            "gclid", "fbclid", "spm", "ref", "ref_src"}
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
    kept = [(k, v) for k, v in pairs if k.lower() not in drop]
    query = urllib.parse.urlencode(sorted(kept))
    return urllib.parse.urlunsplit((scheme, host, path, query, ""))


def _domain(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _merge_results(provider_results: list[tuple[str, list[dict[str, Any]]]],
                   query: str, size: int, per_domain_cap: int = 2) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for provider, items in provider_results:
        for rank, item in enumerate(items):
            url = str(item.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                continue
            norm = _normalize_result_url(url)
            if not norm:
                continue
            rec = merged.get(norm)
            if rec is None:
                rec = {
                    "title": str(item.get("title") or "").strip(),
                    "url": url,
                    "snippet": str(item.get("snippet") or "").strip(),
                    "published_at": str(item.get("published_at") or "").strip(),
                    "providers": [],
                    "rrf": 0.0,
                    "_best_rank": rank,
                    "_trust_penalty": "",
                }
                merged[norm] = rec
            if item.get("_trust_penalty") and not rec.get("_trust_penalty"):
                rec["_trust_penalty"] = str(item.get("_trust_penalty"))
            if provider not in rec["providers"]:
                rec["providers"].append(provider)
            rec["rrf"] += 1.0 / (60.0 + rank + 1)
            # 摘要取更长的一份；标题取更完整的一份
            if len(str(item.get("snippet") or "")) > len(rec["snippet"]):
                rec["snippet"] = str(item.get("snippet") or "").strip()[:1200]
            if len(str(item.get("title") or "")) > len(rec["title"]):
                rec["title"] = str(item.get("title") or "").strip()
            if item.get("published_at") and not rec["published_at"]:
                rec["published_at"] = str(item.get("published_at") or "").strip()
            rec["_best_rank"] = min(rec["_best_rank"], rank)

    ranked: list[dict[str, Any]] = []
    for rec in merged.values():
        rel = _relevance(query, rec)
        rec["relevance"] = round(rel, 3)
        base_score = float(rec["rrf"]) + 0.008 * rel
        if rec.get("_trust_penalty"):
            # 营销/SEO 话术较重的结果降权不删（挤到优质结果后面）
            base_score *= 0.65
        rec["score"] = round(base_score, 5)
        ranked.append(rec)
    ranked.sort(key=lambda r: (r["score"], -r["_best_rank"], len(r["providers"])), reverse=True)

    out: list[dict[str, Any]] = []
    domain_counts: dict[str, int] = {}
    for rec in ranked:
        dom = _domain(rec["url"])
        if per_domain_cap > 0 and dom and domain_counts.get(dom, 0) >= per_domain_cap:
            continue
        if dom:
            domain_counts[dom] = domain_counts.get(dom, 0) + 1
        item = {k: v for k, v in rec.items() if not k.startswith("_")}
        item["rrf_score"] = round(float(rec["rrf"]), 5)
        item.pop("score", None)
        if rec.get("_trust_penalty"):
            item["trust_warning"] = "营销/SEO 话术较多，注意甄别"
        out.append(item)
        if len(out) >= size:
            break
    return out


# ---- 搜索入口 -------------------------------------------------------------

def _provider_callable(provider: str, cfg: dict[str, Any]
                       ) -> Callable[[str, int, dict[str, Any], float], list[dict[str, Any]]] | None:
    if provider.startswith("custom:"):
        pid = provider.split(":", 1)[1]
        return lambda q, s, c, t: _provider_custom(pid, q, s, c, t)
    if provider.startswith("mcp:"):
        pid = provider.split(":", 1)[1]
        return lambda q, s, c, t: _provider_mcp(pid, q, s, c, t)
    return _PROVIDERS.get(provider)


# ---- 限流/故障冷却（429 / IP 限速后在冷却窗口内自动跳过该源，避免每轮陪跑拖慢） ----
_COOLDOWN_LOCK = threading.RLock()
_COOLDOWNS: dict[str, float] = {}
DEFAULT_COOLDOWN_SECONDS = 300.0


def _cooldown_seconds() -> float:
    raw = os.environ.get("YOAI_SEARCH_COOLDOWN_S", "").strip()
    try:
        return max(0.0, float(raw)) if raw else DEFAULT_COOLDOWN_SECONDS
    except ValueError:
        return DEFAULT_COOLDOWN_SECONDS


def _is_rate_limit_error(text: str) -> bool:
    low = str(text or "").lower()
    return ("429" in low or "rate_limit" in low or "rate limit" in low or "too many requests" in low)


def _record_cooldown(provider: str, error_text: str) -> None:
    if _is_rate_limit_error(error_text):
        if provider == "duckduckgo" and "ddg_challenge" in error_text:
            raw = os.environ.get("YOAI_DDG_COOLDOWN_S", "").strip()
            try:
                secs = float(raw) if raw else 120.0
            except ValueError:
                secs = 120.0
        else:
            secs = _cooldown_seconds()
        if secs > 0:
            with _COOLDOWN_LOCK:
                _COOLDOWNS[provider] = time.time() + secs


def _active_cooldowns() -> dict[str, int]:
    now = time.time()
    out: dict[str, int] = {}
    with _COOLDOWN_LOCK:
        expired = [k for k, until in _COOLDOWNS.items() if until <= now]
        for k in expired:
            _COOLDOWNS.pop(k, None)
        for k, until in _COOLDOWNS.items():
            out[k] = max(1, int(round(until - now)))
    return out


def clear_search_cooldowns() -> None:
    """清空限流冷却记录（供测试与设置页手动重置）。"""
    with _COOLDOWN_LOCK:
        _COOLDOWNS.clear()


def _run_provider(provider: str, query: str, size: int, cfg: dict[str, Any],
                  timeout: float, runner: Callable[..., list[dict[str, Any]]] | None = None
                  ) -> tuple[str, list[dict[str, Any]] | None, str]:
    fn = runner or _provider_callable(provider, cfg)
    if fn is None:
        return provider, None, "未知 provider"
    try:
        items = fn(query, size, cfg, timeout)
        if runner is None:
            with _COOLDOWN_LOCK:
                _COOLDOWNS.pop(provider, None)
        return provider, items, ""
    except Exception as exc:  # noqa: BLE001 - 单个源失败不拖垮聚合
        err = f"{type(exc).__name__}: {exc}"
        if runner is None:
            # 只对真实外部源记冷却；测试注入的 runner_map 不污染全局冷却状态
            _record_cooldown(provider, err)
        _log.warning("search provider %s failed: %s: %s", provider, type(exc).__name__, exc)
        return provider, None, err


def _query_providers(query: str, size: int, cfg: dict[str, Any], providers: list[str],
                     timeout: float) -> dict[str, Any]:
    collected: list[tuple[str, list[dict[str, Any]]]] = []
    succeeded: list[str] = []
    failed: list[dict[str, str]] = []
    if providers:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(providers))) as pool:
            futs = [pool.submit(_run_provider, p, query, size, cfg, timeout) for p in providers]
            for fut in concurrent.futures.as_completed(futs):
                provider, items, err = fut.result()
                if items is not None:
                    succeeded.append(provider)
                    collected.append((provider, items))
                else:
                    failed.append({"provider": provider, "error": err[:200]})
    return {"collected": collected, "succeeded": succeeded, "failed": failed}


def run_search(query: str, size: int = 5, *, data_dir: Path | str | None = None,
               config: dict[str, Any] | None = None, timeout: float | None = None,
               providers_override: list[str] | None = None,
               runner_map: dict[str, Callable[..., list[dict[str, Any]]]] | None = None,
               relevance_threshold: float | None = None
               ) -> dict[str, Any]:
    """执行一次多源搜索并返回可直接 JSON 序列化的结果字典。"""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return {"ok": False, "error": "查询词为空", "count": 0, "results": []}
    size = max(1, min(20, int(size)))
    cfg = config if isinstance(config, dict) else SearchConfig(data_dir).load()
    timeout = float(timeout if timeout is not None else
                    (os.environ.get("YOAI_SEARCH_TIMEOUT") or DEFAULT_PROVIDER_TIMEOUT))
    providers = providers_override if providers_override is not None else _selected_providers(cfg)
    if isinstance(cfg, dict) and not cfg.get("_data_dir") and data_dir:
        cfg = dict(cfg)
        cfg["_data_dir"] = str(data_dir)
    # 冷却中的源先跳过，不让已知限流的源拖慢本轮或污染并发池
    cooldown_skipped = _active_cooldowns() if runner_map is None else {}
    active_providers = [p for p in providers if p not in cooldown_skipped]
    if relevance_threshold is None:
        raw_threshold = os.environ.get("YOAI_SEARCH_RELEVANCE_THRESHOLD", "").strip()
        try:
            threshold = float(raw_threshold) if raw_threshold else DEFAULT_RELEVANCE_THRESHOLD
        except ValueError:
            threshold = DEFAULT_RELEVANCE_THRESHOLD
    else:
        threshold = float(relevance_threshold)
    threshold = max(0.0, min(1.0, threshold))

    def dispatch(provider: str, qtext: str):
        if runner_map is not None:
            fn = runner_map.get(provider)
            if fn is None:
                return provider, None, "测试环境未提供该来源"
        else:
            fn = _provider_callable(provider, cfg)
        return _run_provider(provider, qtext, size, cfg, timeout, fn)

    def collect_round(qtext: str) -> dict[str, Any]:
        if runner_map is None:
            res = _query_providers(qtext, size, cfg, active_providers, timeout)
        else:
            collected: list[tuple[str, list[dict[str, Any]]]] = []
            succeeded: list[str] = []
            failed: list[dict[str, str]] = []
            for p in active_providers:
                provider, items, err = dispatch(p, qtext)
                if items is not None:
                    succeeded.append(provider)
                    collected.append((provider, items))
                else:
                    failed.append({"provider": p, "error": err[:200]})
                    if _is_rate_limit_error(err):
                        with _COOLDOWN_LOCK:
                            # runner_map 测试路径同样支持冷却，但下次 collect_round 会按 active_providers 再过滤
                            pass
            res = {"collected": collected, "succeeded": succeeded, "failed": failed}
        skipped_now = cooldown_skipped.get("__current__") or cooldown_skipped
        for p in providers:
            if p not in active_providers and p in skipped_now:
                res["failed"].append({"provider": p, "error": f"cooldown ({skipped_now[p]}s remaining，此前触发限流自动冷却)"})
        return res

    variants = query_variants(q)
    all_succeeded: list[str] = []
    all_failed: list[dict[str, str]] = []
    queries_tried: list[str] = []
    fallback_used = False
    best_merged: list[dict[str, Any]] = []
    best_query = q
    best_rel = 0.0
    raw_count = 0
    filtered_out = 0
    best_source_count = 0
    candidate_limit = max(size * 3, size)
    free_serp_cooling = "freeserp" in cooldown_skipped
    safety_enabled = bool(cfg.get("safety_filter_enabled", True))
    blocked_domains = normalize_blocked_domains(cfg.get("blocked_domains"))
    safety_filtered_out = 0
    safety_reasons: dict[str, int] = {}

    for qtext in variants:
        first = collect_round(qtext)

        # 全部主源失败：用 freeserp 兜底（自身未在限流冷却时）
        if not first["succeeded"] and "freeserp" not in providers and not free_serp_cooling:
            provider, items, err = dispatch("freeserp", qtext)
            fallback_used = True
            if items is not None:
                first["collected"].append(("freeserp", items))
                first["succeeded"].append("freeserp")
            else:
                first["failed"].append({"provider": "freeserp", "error": err[:200]})

        if safety_enabled or blocked_domains:
            clean_collected, n_blocked, reasons = filter_provider_results(
                first["collected"], enabled=safety_enabled, blocked_domains=blocked_domains)
            first["collected"] = clean_collected
            safety_filtered_out += n_blocked
            for rk, rv in reasons.items():
                safety_reasons[rk] = safety_reasons.get(rk, 0) + rv

        queries_tried.append(qtext)
        for name in first["succeeded"]:
            if name not in all_succeeded:
                all_succeeded.append(name)
        all_failed.extend(first["failed"])

        merged_raw = _merge_results(first["collected"], qtext, candidate_limit)
        raw_count += len(merged_raw)
        if merged_raw:
            best_rel = max(best_rel, max(r["relevance"] for r in merged_raw))
        filtered = [r for r in merged_raw if r["relevance"] >= threshold]
        filtered_out += len(merged_raw) - len(filtered)
        if filtered:
            best_merged = filtered[:size]
            best_query = qtext
            best_source_count = sum(1 for _, items in first["collected"] if items)
            break

    # 去重 failed（同 provider 同错误只留一条）
    seen_fail: set[tuple[str, str]] = set()
    failed_clean = []
    for f in all_failed:
        key = (f["provider"], f["error"])
        if key not in seen_fail:
            seen_fail.add(key)
            failed_clean.append(f)

    ok = bool(all_succeeded) and bool(best_merged)
    out: dict[str, Any] = {
        "ok": ok,
        "query": q,
        "queries_tried": queries_tried,
        "best_query": best_query if best_merged else "",
        "count": len(best_merged),
        "relevance_threshold": threshold,
        "best_relevance": round(best_rel, 3),
        "filtered_out": filtered_out,
        "safety_filtered_out": safety_filtered_out,
        "providers": {
            "succeeded": sorted(set(all_succeeded)),
            "failed": failed_clean,
        },
        "fallback_used": fallback_used,
        "results": best_merged,
        # 交叉验证真实状态：≥2 个独立来源成功返回结果才算交叉验证成立
        "source_count": best_source_count,
        "cross_validated": best_source_count >= 2,
        "corroborated_count": sum(1 for r in best_merged if len(r.get("providers") or []) >= 2),
        "degraded": bool(fallback_used or (ok and best_source_count < 2)),
    }
    if not all_succeeded:
        out["error"] = "所有搜索来源均失败：" + "; ".join(
            f"{f['provider']}（{f['error']}）" for f in failed_clean[:4]) or "无可用搜索来源"
    elif not best_merged:
        if raw_count:
            out["notice"] = (f"已过滤 {filtered_out} 条低相关结果（相关度低于 {threshold:.2f}），"
                             "可尝试换更具体的关键词")
        else:
            out["notice"] = "搜索来源返回了 0 条结果，可尝试换更具体的关键词"
    else:
        # 高密度状态解读：程序先把交叉验证结论和原因说明白，模型无需再推断或写长段解释
        if out["cross_validated"]:
            out["notice"] = (f"交叉验证成立：{best_source_count} 个来源均返回结果，"
                             f"{out['corroborated_count']} 条获多源共同命中。")
        else:
            fail_names = [f["provider"] for f in failed_clean if f["provider"] not in all_succeeded]
            reason = f"其余来源未成功：{', '.join(fail_names[:4])}" if fail_names else "未配置第二个可用来源"
            out["notice"] = (f"交叉验证未成立：仅 {best_source_count} 个来源返回结果"
                             f"{'（' + '、'.join(sorted(set(all_succeeded))) + '）' if all_succeeded else ''}；"
                             f"{reason}。结论仅作单源参考，建议交叉核实关键事实。")
    if safety_filtered_out:
        note = f"安全过滤拦截 {safety_filtered_out} 条提示注入/诈骗垃圾结果。"
        out["notice"] = (out.get("notice", "") + note) or note
    return out


# ---- web_fetch：公开地址校验 + 正文提取 + 可选 Jina ------------------------

def _ensure_public_https(url: str) -> str:
    value = str(url or "").strip()
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError as exc:
        raise ValueError("URL 格式不合法") from exc
    if parsed.scheme.lower() != "https":
        raise ValueError("仅支持 https 地址（防止访问本地/内网资源）")
    if parsed.username or parsed.password:
        raise ValueError("URL 不能包含用户名或密码")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL 缺少主机名")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise ValueError("不允许访问本机或内网地址")
    port = parsed.port or 443
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"域名解析失败：{host}") from exc
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if not ip.is_global:
            raise ValueError(f"不允许访问内网或保留地址：{host}")
    return value


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        try:
            _ensure_public_https(target)
        except ValueError as exc:
            raise urllib.error.URLError(f"重定向被拦截：{exc}") from exc
        return super().redirect_request(req, fp, code, msg, headers, target)


def _strip_html(raw: str) -> tuple[str, str]:
    title = ""
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
    if m:
        title = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1)))).strip()
    text = re.sub(r"(?is)<!--.*?-->", " ", raw)
    text = re.sub(r"(?is)<(head|title)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?is)<(script|style|noscript|svg|template|iframe|canvas|nav|footer|aside|form)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?is)</?(nav|footer|aside|form)[^>]*>", "\n", text)
    text = re.sub(r"(?is)<br\s*/?>", "\n", text)
    text = re.sub(r"(?is)</(p|div|section|article|li|ul|ol|h[1-6]|tr|table|blockquote|pre)>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = []
    for line in text.splitlines():
        cleaned = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
    # 合并过密的换行，并去掉连续重复的短导航行
    out: list[str] = []
    prev = ""
    for line in lines:
        if line == prev and len(line) < 40:
            continue
        out.append(line)
        prev = line
    return title, "\n".join(out).strip()


def _extract_content(raw: str, content_type: str) -> tuple[str, str]:
    if "html" in content_type.lower() or re.search(r"(?is)<(html|body|div|p)[\s>]", raw[:5000]):
        return _strip_html(raw)
    text = raw.strip()
    title = ""
    m = re.match(r"(?m)^Title:\s*(.+)$", text)
    if m:
        title = m.group(1).strip()
    return title, re.sub(r"\r\n?", "\n", text)


def _fetch_local(url: str, timeout: float) -> dict[str, Any]:
    _ensure_public_https(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler)
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with opener.open(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        _ensure_public_https(final_url)
        ctype = resp.headers.get("Content-Type", "") or ""
        raw_bytes = resp.read(500_000)
        charset = resp.headers.get_content_charset() or "utf-8"
    raw = raw_bytes.decode(charset, errors="replace")
    title, text = _extract_content(raw, ctype)
    return {"final_url": final_url, "title": title, "content": text,
            "extractor": "local"}


def _jina_reader(url: str, api_key: str, timeout: float) -> dict[str, Any]:
    target = "https://r.jina.ai/" + url
    headers = {"User-Agent": _UA, "Accept": "text/plain"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(target, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(500_000).decode("utf-8", errors="replace")
    title = ""
    content = raw.strip()
    m = re.match(r"(?m)^Title:\s*(.+)$", content)
    if m:
        title = m.group(1).strip()
    return {"final_url": url, "title": title, "content": content,
            "extractor": "jina"}


def run_fetch(url: str, max_chars: int = 12000, *,
              data_dir: Path | str | None = None,
              config: dict[str, Any] | None = None,
              timeout: float | None = None) -> dict[str, Any]:
    """抓取公开 https 网页并返回结构化正文。"""
    max_chars = max(500, min(30000, int(max_chars)))
    url = str(url or "").strip()
    try:
        url.encode("ascii")
    except UnicodeEncodeError:
        from urllib.parse import quote
        url = quote(url, safe=":/?#[]@!$&'()*+,;=%")
    cfg = config if isinstance(config, dict) else SearchConfig(data_dir).load()
    timeout = float(timeout or DEFAULT_FETCH_TIMEOUT)
    try:
        _ensure_public_https(url)
    except ValueError as exc:
        return {"ok": False, "url": url, "error": str(exc)}

    jina_mode = str(cfg.get("jina_mode") or "off").lower()
    jina_key = str(cfg.get("jina_api_key") or "")

    local_result: dict[str, Any] | None = None
    local_error = ""
    if jina_mode != "always":
        try:
            local_result = _fetch_local(url, timeout)
        except Exception as exc:  # noqa: BLE001 - 本地提取失败时再尝试 Jina
            _log.debug("local fetch extraction failed for %s: %s", url, exc)
            local_error = f"{type(exc).__name__}: {exc}"

    need_jina = jina_mode == "always" or (
        jina_mode == "fallback" and (
            local_result is None or len(local_result.get("content", "")) < JINA_FALLBACK_THRESHOLD
        )
    )
    result: dict[str, Any] | None = local_result
    jina_error = ""
    if need_jina:
        try:
            result = _jina_reader(url, jina_key, max(timeout, 30.0))
        except Exception as exc:  # noqa: BLE001 - Jina 补抓失败按抓取失败返回
            _log.debug("jina reader failed for %s: %s", url, exc)
            jina_error = f"{type(exc).__name__}: {exc}"

    if result is None:
        err = local_error or jina_error or "抓取失败"
        if jina_error and local_error:
            err = f"本地抓取失败（{local_error}）；Jina 补抓失败（{jina_error}）"
        return {"ok": False, "url": url, "error": err}

    safety_enabled = bool(cfg.get("safety_filter_enabled", True))
    content, injection_redactions = filter_fetch_content(
        str(result.get("content") or "").strip(), enabled=safety_enabled)
    if not content:
        return {"ok": False, "url": url, "error": "页面正文为空（可能需要登录或由脚本渲染）",
                "title": result.get("title", ""), "extractor": result.get("extractor", "local")}
    truncated = len(content) > max_chars
    out: dict[str, Any] = {
        "ok": True,
        "url": url,
        "final_url": result.get("final_url", url),
        "title": result.get("title", ""),
        "extractor": result.get("extractor", "local"),
        "chars": len(content),
        "truncated": truncated,
        "content": content[:max_chars],
    }
    if injection_redactions:
        out["injection_redactions"] = injection_redactions
    if jina_mode == "fallback" and result.get("extractor") == "jina" and jina_key == "":
        out["privacy_note"] = "正文由 Jina Reader 补抓，公开链接已发送给 Jina（免 Key 限速 20 RPM）"
    if jina_error and local_result is not None:
        out["jina_error"] = jina_error
    return out


# ---- 工具层便捷函数（tools_builtin 调用）---------------------------------

def search_tool_text(query: str, size: int = 5,
                     data_dir: Path | str | None = None) -> str:
    result = run_search(query, size, data_dir=data_dir)
    return wrap_untrusted(json.dumps(result, ensure_ascii=False), source="web_search")


def fetch_tool_text(url: str, max_chars: int = 12000,
                    data_dir: Path | str | None = None) -> str:
    result = run_fetch(url, max_chars, data_dir=data_dir)
    return wrap_untrusted(json.dumps(result, ensure_ascii=False), source="web_fetch")


def test_provider(query: str, size: int = 3, *,
                  data_dir: Path | str | None = None,
                  config: dict[str, Any] | None = None) -> dict[str, Any]:
    """设置页「测试搜索」：用当前草稿/已保存配置跑一次，返回摘要。"""
    started = time.monotonic()
    result = run_search(query, size, data_dir=data_dir, config=config, timeout=15.0)
    summary = {
        "ok": bool(result.get("ok")),
        "query": result.get("query", query),
        "queries_tried": result.get("queries_tried", []),
        "count": result.get("count", 0),
        "providers": result.get("providers", {}),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "results": [
            {k: r.get(k) for k in ("title", "url", "providers", "relevance")
             if r.get(k) not in (None, "", [])}
            for r in (result.get("results") or [])[:size]
        ],
    }
    if result.get("error"):
        summary["error"] = result["error"]
    if result.get("notice"):
        summary["notice"] = result["notice"]
    return summary