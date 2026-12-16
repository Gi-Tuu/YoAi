"""桌面端模型网关配置（YoAi 侧，纯标准库）。

持久化位置：<data_dir>/model_config.json（与 config.json 同目录）
用户在 UI 里填 base_url / api_key / model，保存后由 runtime 注入环境变量
并重建主对话模型，无需编辑 .env、无需重启 exe。

安全约定：
- key 落本地配置文件（在 dist/output/ 下，已 gitignore），**不写日志、不回显**；
- 给前端的视图一律走 ``masked()``：key 只留后 4 位；
- 配置只在用户显式保存时才注入 os.environ，进程重启后由 runtime 重新读取。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()
_VALID_BACKENDS = {"openai", "responses"}


def mask_key(key: str) -> str:
    """脱敏显示：sk-xxxx...abcd，只留前缀与后 4 位；空串原样返回。"""
    value = str(key or "")
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:3]}{'*' * 8}{value[-4:]}"


class ModelConfig:
    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / "model_config.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        with _LOCK:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        """保存配置。key 为空字符串时保留旧值（前端脱敏显示，不回传完整 key）。"""
        with _LOCK:
            data = self.load()
            allowed = ("backend", "base_url", "api_key", "model", "headers", "context_window")
            for k in allowed:
                if k not in patch:
                    continue
                v = patch[k]
                # 空 api_key = 用户没改（前端显示的是脱敏串），保留原值
                if k == "api_key" and not str(v or "").strip():
                    continue
                if k == "context_window":
                    # 可选：模型上下文窗口（token），空串/非法值按不设置处理
                    try:
                        n = int(float(v))
                    except (TypeError, ValueError):
                        n = 0
                    data[k] = n if n > 0 else ""
                    continue
                data[k] = v
            backend = str(data.get("backend", "")).strip().lower()
            if backend and backend not in _VALID_BACKENDS:
                raise ValueError(f"不支持的后端：{backend}")
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            tmp.replace(self.path)
            return data

    def clear(self) -> None:
        with _LOCK:
            if self.path.exists():
                self.path.unlink()

    def masked(self) -> dict[str, Any]:
        """给前端的安全视图：api_key 只留后 4 位。"""
        data = self.load()
        out = {k: data.get(k, "") for k in
               ("backend", "base_url", "model", "context_window")}
        out["api_key"] = mask_key(str(data.get("api_key", "")))
        out["headers"] = data.get("headers") or {}
        out["configured"] = bool(data.get("base_url") and data.get("api_key") and data.get("model"))
        return out

    def apply_to_env(self) -> None:
        """把配置注入 os.environ（仅当前进程内存，不落盘、不回显）。"""
        data = self.load()
        backend = str(data.get("backend", "openai")).strip().lower() or "openai"
        base = str(data.get("base_url", "")).strip()
        key = str(data.get("api_key", "")).strip()
        model = str(data.get("model", "")).strip()
        if not (base and key and model):
            return
        # 可选：模型上下文窗口（token）→ 注入 YOAI_MODEL_CONTEXT_WINDOW，供压缩预算对齐
        if "context_window" in data:
            try:
                cw = int(data.get("context_window") or 0)
            except (TypeError, ValueError):
                cw = 0
            if cw > 0:
                os.environ["YOAI_MODEL_CONTEXT_WINDOW"] = str(cw)
            else:
                os.environ.pop("YOAI_MODEL_CONTEXT_WINDOW", None)
        if backend == "responses":
            os.environ["YOAI_RESPONSES_BASE_URL"] = base
            os.environ["YOAI_RESPONSES_API_KEY"] = key
            os.environ["YOAI_RESPONSES_MODEL"] = model
            headers = data.get("headers") or {}
            if isinstance(headers, dict) and headers:
                os.environ["YOAI_RESPONSES_HEADERS"] = ",".join(
                    f"{k}={v}" for k, v in headers.items()
                )
            os.environ["YOAI_MODEL_BACKEND"] = "responses"
        else:
            os.environ["YOAI_BASE_URL"] = base
            os.environ["YOAI_API_KEY"] = key
            os.environ["YOAI_MODEL"] = model
            os.environ.pop("YOAI_MODEL_BACKEND", None)
