"""Codex 配置兼容层 —— 让 YoAi 直接读 Codex 的 config.toml / auth.json。

设计目标（2026-12-09）：你给的四份 Codex/API 配置变体，YoAi 都能吃：

| 变体 | 认证来源 | 开关 |
|---|---|---|
| bearer token | `experimental_bearer_token` | `requires_openai_auth=false` |
| auth.json | `auth.json` 的 `OPENAI_API_KEY` | `requires_openai_auth=true` |
| plain | 同上两种 | 无 wire_api 字段 |
| websocket 声明 | 同上 | `supports_websockets=true`（**实测服务端不支持 WS，记录但不启用**）|

安全约定：
- key 只在内存里传给适配器，**不回显、不写日志、不写盘、不进 describe()**；
- 本模块不修改 Codex 配置文件（只读）；
- `tomllib` 是 Python 3.11+ 标准库，零第三方依赖。

用法：
```
YOAI_CODEX_CONFIG=<config.toml 路径>   # 默认 ~/.codex/config.toml
YOAI_CODEX_AUTH=<auth.json 路径>       # 默认 <config.toml 同目录>/auth.json
YOAI_CODEX_PROVIDER=<provider 名>       # 可选，覆盖 config.toml 的 model_provider
YOAI_MODEL_BACKEND=codex                # 启用（沿用已有开关，不改默认行为）
```

`wire_api` 必须是 `responses`；其它值（如 `chat`）不启用本层，避免误接。
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CodexConfig:
    """从 Codex 配置解析出的最小可用模型连接信息（不含 key 的表示见 describe）。"""

    base_url: str
    model: str
    api_key: str
    headers: dict[str, str]
    model_catalog_url: str = ""
    wire_api: str = ""
    supports_websockets: bool = False
    source: str = ""

    def describe(self) -> dict[str, Any]:
        """可安全写日志/回显的摘要：不含 api_key / headers 里的敏感值。"""
        return {
            "base_url": self.base_url, "model": self.model,
            "model_catalog_url": self.model_catalog_url,
            "wire_api": self.wire_api,
            "supports_websockets": self.supports_websockets,
            "header_names": sorted(self.headers.keys()),
            "auth_present": bool(self.api_key),
            "source": self.source,
        }


def _default_config_path() -> Path:
    explicit = os.environ.get("YOAI_CODEX_CONFIG", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".codex" / "config.toml"


def _read_auth(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_codex_config(config_path: Path | None = None) -> CodexConfig | None:
    """读 Codex 配置并返回连接信息；配置缺失/不完整时返回 None（fail closed）。"""
    path = Path(config_path) if config_path is not None else _default_config_path()
    if not path.exists():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None

    provider_name = str(
        os.environ.get("YOAI_CODEX_PROVIDER", "").strip() or data.get("model_provider", "")
    )
    if not provider_name:
        return None
    providers = data.get("model_providers") or {}
    provider = providers.get(provider_name) if isinstance(providers, dict) else None
    if not isinstance(provider, dict):
        return None
    base_url = str(provider.get("base_url", "")).strip().rstrip("/")
    model = str(data.get("model", "")).strip()
    if not base_url or not model:
        return None

    wire_api = str(data.get("wire_api", "")).strip().lower()
    # 只有 responses 才由 ResponsesAdapter 处理；别的值 fail closed
    if wire_api and wire_api != "responses":
        return None

    # 认证：优先 bearer token；否则从 auth.json 取 OPENAI_API_KEY
    key = str(data.get("experimental_bearer_token", "")).strip()
    auth_path = Path(os.environ.get("YOAI_CODEX_AUTH", "").strip()).expanduser() \
        if os.environ.get("YOAI_CODEX_AUTH", "").strip() \
        else path.parent / "auth.json"
    is_auth = bool(data.get("requires_openai_auth", False))
    if not key:
        auth = _read_auth(auth_path)
        key = str(auth.get("OPENAI_API_KEY", "")).strip()
        # requires_openai_auth=true 但 auth.json 没 key → 仍 fail closed（下面统一判断）
    if not key:
        return None

    headers: dict[str, str] = {}
    raw_headers = data.get("http_headers") or {}
    if isinstance(raw_headers, dict):
        for k, v in raw_headers.items():
            headers[str(k).strip()] = str(v).strip()

    return CodexConfig(
        base_url=base_url, model=model, api_key=key, headers=headers,
        model_catalog_url=str(provider.get("model_catalog_url", "")).strip(),
        wire_api=wire_api or "responses",
        supports_websockets=bool(data.get("supports_websockets", False)),
        source=str(path),
    )
