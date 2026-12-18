"""外部智能体配置存储：内置项覆盖（改名 / 停用 / 隐藏）+ 用户自定义智能体。

文件：<data_dir>/external_agents.json
- 原子写（临时文件 + os.replace）+ fsync；
- 损坏时备份为 .corrupt 并回退默认值，不阻塞启动；
- API Key 经 yoai.adapters.secret 保护后落盘，对外只暴露 api_key_set 布尔。
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from yoai.adapters.secret import protect_secret, unprotect_secret

SCHEMA_VERSION = 1
CUSTOM_KINDS = ("cli", "openai", "bridge")
BRIDGE_TYPES = ("mcp_mailbox",)
MAX_NAME = 40
MIN_TIMEOUT = 5.0
MAX_TIMEOUT = 600.0


class AgentConfigError(ValueError):
    """用户提交的外部智能体配置不合法。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_name(value: Any) -> str:
    name = str(value or "").strip()
    if not name:
        raise AgentConfigError("名称不能为空")
    if len(name) > MAX_NAME:
        raise AgentConfigError(f"名称过长（最多 {MAX_NAME} 字）")
    return name


def _clean_timeout(value: Any, default: float = 60.0) -> float:
    if value in (None, ""):
        return default
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        raise AgentConfigError("超时时间必须是数字") from None
    if timeout < MIN_TIMEOUT or timeout > MAX_TIMEOUT:
        raise AgentConfigError(f"超时时间需在 {int(MIN_TIMEOUT)}–{int(MAX_TIMEOUT)} 秒之间")
    return timeout


def _clean_cli(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AgentConfigError("CLI 配置缺失")
    command_raw = raw.get("command")
    if isinstance(command_raw, str):
        command = [line.strip() for line in command_raw.splitlines() if line.strip()]
    elif isinstance(command_raw, list):
        command = [str(part) for part in command_raw if str(part).strip() != ""]
    else:
        command = []
    if not command:
        raise AgentConfigError("命令模板不能为空")
    if not any("{message}" in part for part in command):
        raise AgentConfigError("命令模板必须包含 {message} 占位符")
    if not command[0].strip():
        raise AgentConfigError("命令第一项不能为空")
    cwd = str(raw.get("cwd") or "").strip()
    if cwd and not Path(cwd).is_dir():
        raise AgentConfigError(f"工作目录不存在：{cwd}")
    return {
        "command": command,
        "cwd": cwd,
        "json_output": bool(raw.get("json_output", False)),
    }


def _clean_openai(raw: Any, existing_key: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AgentConfigError("OpenAI 兼容配置缺失")
    base_url = str(raw.get("base_url") or "").strip()
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AgentConfigError("接口地址需以 http:// 或 https:// 开头")
    model = str(raw.get("model") or "").strip()
    if not model:
        raise AgentConfigError("模型名不能为空")
    api_key_raw = raw.get("api_key")
    if api_key_raw is None or str(api_key_raw) == "":
        api_key_enc = existing_key  # 留空表示保持原有密钥
    else:
        api_key_enc = protect_secret(str(api_key_raw).strip())
    if not api_key_enc:
        raise AgentConfigError("API Key 不能为空")
    system_prompt = str(raw.get("system_prompt") or "").strip()
    if len(system_prompt) > 4000:
        raise AgentConfigError("系统提示词过长（最多 4000 字）")
    try:
        max_tokens = int(raw.get("max_tokens") or 1024)
    except (TypeError, ValueError):
        raise AgentConfigError("最大输出 Token 必须是整数") from None
    if max_tokens < 16 or max_tokens > 32768:
        raise AgentConfigError("最大输出 Token 需在 16–32768 之间")
    return {
        "base_url": base_url.rstrip("/"),
        "api_key_enc": api_key_enc,
        "model": model,
        "system_prompt": system_prompt,
        "max_tokens": max_tokens,
    }


def _clean_bridge(raw: Any) -> dict[str, Any]:
    """信箱桥配置：目前仅 mcp_mailbox（YoAi 原生文件信箱，外部应用经 MCP 取信/回信）。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise AgentConfigError("信箱桥配置缺失")
    bridge_type = str(raw.get("type") or "mcp_mailbox").strip().lower()
    if bridge_type not in BRIDGE_TYPES:
        raise AgentConfigError("信箱桥方式仅支持 mcp_mailbox")
    return {"type": bridge_type}


class ExternalAgentStore:
    """external_agents.json 的读写与校验。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict[str, Any] = self._default()
        self._load()

    @staticmethod
    def _default() -> dict[str, Any]:
        return {"v": SCHEMA_VERSION, "overrides": {}, "custom": {}, "hidden_builtin": []}

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("root is not object")
        except (json.JSONDecodeError, OSError, ValueError):
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            self._data = self._default()
            return
        data = self._default()
        overrides = raw.get("overrides")
        if isinstance(overrides, dict):
            for key, val in overrides.items():
                if isinstance(val, dict):
                    entry: dict[str, Any] = {}
                    if isinstance(val.get("display_name"), str):
                        entry["display_name"] = val["display_name"][:MAX_NAME]
                    if isinstance(val.get("enabled"), bool):
                        entry["enabled"] = val["enabled"]
                    data["overrides"][str(key)] = entry
        custom = raw.get("custom")
        if isinstance(custom, dict):
            for cid, rec in custom.items():
                if isinstance(rec, dict) and str(cid).startswith("c_"):
                    data["custom"][str(cid)] = rec
        hidden = raw.get("hidden_builtin")
        if isinstance(hidden, list):
            data["hidden_builtin"] = [str(x) for x in hidden if str(x)]
        self._data = data

    def _save(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".yoai-agents-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # ---- 内置项覆盖 ----
    def builtin_override(self, name: str) -> dict[str, Any]:
        return copy.deepcopy(self._data["overrides"].get(name, {}))

    def hidden_builtin(self) -> list[str]:
        return list(self._data["hidden_builtin"])

    def set_builtin_override(
        self, name: str, *, display_name: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        entry = self._data["overrides"].get(name, {})
        if display_name is not None:
            cleaned = str(display_name).strip()
            if len(cleaned) > MAX_NAME:
                raise AgentConfigError(f"名称过长（最多 {MAX_NAME} 字）")
            if cleaned:
                entry["display_name"] = cleaned
            else:
                entry.pop("display_name", None)
        if enabled is not None:
            entry["enabled"] = bool(enabled)
        if entry:
            self._data["overrides"][name] = entry
        else:
            self._data["overrides"].pop(name, None)
        self._save()
        return copy.deepcopy(entry)

    def hide_builtin(self, name: str) -> None:
        hidden = self._data["hidden_builtin"]
        if name not in hidden:
            hidden.append(name)
            self._save()

    def restore_builtins(self) -> int:
        count = len(self._data["hidden_builtin"])
        if count:
            self._data["hidden_builtin"] = []
            self._save()
        return count

    # ---- 自定义智能体 ----
    def custom_records(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._data["custom"])

    def get_custom(self, cid: str) -> dict[str, Any] | None:
        rec = self._data["custom"].get(cid)
        return copy.deepcopy(rec) if rec else None

    def api_key_of(self, rec: dict[str, Any]) -> str:
        token = str((rec.get("openai") or {}).get("api_key_enc", ""))
        return unprotect_secret(token)

    def create_custom(self, payload: dict[str, Any]) -> dict[str, Any]:
        rec = self._build_custom(payload, existing=None, cid="c_" + uuid.uuid4().hex[:8])
        self._data["custom"][rec["id"]] = rec
        self._save()
        return copy.deepcopy(rec)

    def update_custom(self, cid: str, patch: dict[str, Any]) -> dict[str, Any]:
        existing = self._data["custom"].get(cid)
        if not existing:
            raise AgentConfigError("外部智能体不存在")
        merged = copy.deepcopy(existing)
        for key in ("name", "kind", "timeout_s", "enabled", "cli", "openai", "bridge"):
            if key in patch and patch[key] is not None:
                merged[key] = patch[key]
        rec = self._build_custom(merged, existing=existing, cid=cid)
        self._data["custom"][cid] = rec
        self._save()
        return copy.deepcopy(rec)

    def delete_custom(self, cid: str) -> bool:
        existed = self._data["custom"].pop(cid, None) is not None
        if existed:
            self._save()
        return existed

    def _build_custom(
        self, payload: dict[str, Any], *, existing: dict[str, Any] | None, cid: str,
    ) -> dict[str, Any]:
        name = _clean_name(payload.get("name"))
        kind = str(payload.get("kind") or "").strip().lower()
        if kind not in CUSTOM_KINDS:
            raise AgentConfigError("接入方式仅支持 cli、openai 或 bridge")
        timeout_s = _clean_timeout(payload.get("timeout_s"))
        enabled = bool(payload.get("enabled", True)) if existing is None else bool(
            payload.get("enabled", existing.get("enabled", True)))
        old_key = ""
        if existing and isinstance(existing.get("openai"), dict):
            old_key = str(existing["openai"].get("api_key_enc", ""))
        rec: dict[str, Any] = {
            "id": cid,
            "name": name,
            "kind": kind,
            "enabled": enabled,
            "timeout_s": timeout_s,
            "created_at": (existing or {}).get("created_at") or _now(),
            "updated_at": _now(),
        }
        if kind == "cli":
            rec["cli"] = _clean_cli(payload.get("cli"))
        elif kind == "openai":
            rec["openai"] = _clean_openai(payload.get("openai"), old_key)
        else:
            rec["bridge"] = _clean_bridge(payload.get("bridge"))
        return rec