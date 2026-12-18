"""外部智能体中心：内置探测清单 + 用户自定义智能体，统一管理、测试与构建适配器。

id 约定：
- 内置项 id = 原始注册名（如 "Claude Code"、"DeepSeek (Anthropic)"、"Qoder"）；
- 自定义项 id = "c_xxxxxxxx"。

API Key 只保存在 store 的加密字段里：describe 只输出 api_key_set 布尔，不回显原文。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from yoai.adapters.base import AdapterResult, PeerAdapter
from yoai.adapters.cli_adapter import CliAgentAdapter
from yoai.adapters.custom_adapter import OpenAICompatCustomAdapter
from yoai.adapters.mailbox import MailboxBridgeAdapter
from yoai.adapters.registry import build_registry
from yoai.adapters.store import AgentConfigError, ExternalAgentStore
from yoai.bridge import Mailbox

TEST_PROMPT = "这是一条连接测试，请只回复 OK。"
L1_TEST_DETAIL = "仅支持唤起应用，不能自动收发消息"


class ExternalAgentHub:
    def __init__(self, data_dir: str | Path, *, drop_dir: str | Path | None = None) -> None:
        self.data_dir = Path(data_dir)
        if drop_dir is None:
            drop_dir = self.data_dir / "drops"
        self.store = ExternalAgentStore(self.data_dir / "external_agents.json")
        self._drop_dir = drop_dir
        self.bridge_root = self.data_dir / "bridge"
        self._builtin: dict[str, PeerAdapter] = {}
        self._custom: dict[str, PeerAdapter] = {}
        self._hidden: set[str] = set()
        self._build_builtin()
        self._build_custom()

    # ---- 构建 ----
    def _build_builtin(self) -> None:
        raw = build_registry(self._drop_dir)
        builtin: dict[str, PeerAdapter] = {}
        hidden = set(self.store.hidden_builtin())
        for original_name, adapter in raw.items():
            override = self.store.builtin_override(original_name)
            adapter.enabled = bool(override.get("enabled", True))
            display = str(override.get("display_name") or original_name)
            adapter.name = display
            builtin[original_name] = adapter
        self._builtin = builtin
        self._hidden = hidden

    def _build_custom(self) -> None:
        custom: dict[str, PeerAdapter] = {}
        for cid, rec in self.store.custom_records().items():
            adapter = self._adapter_from_record(rec)
            if adapter is not None:
                custom[cid] = adapter
        self._custom = custom

    def _adapter_from_record(self, rec: dict[str, Any]) -> PeerAdapter | None:
        kind = rec.get("kind")
        try:
            timeout_s = float(rec.get("timeout_s", 60.0))
        except (TypeError, ValueError):
            timeout_s = 60.0
        enabled = bool(rec.get("enabled", True))
        name = str(rec.get("name") or rec.get("id") or "外部智能体")
        if kind == "cli":
            cfg = rec.get("cli") or {}
            command = cfg.get("command")
            if not isinstance(command, list) or not command:
                return None
            return CliAgentAdapter(
                name, [str(p) for p in command],
                enabled=enabled, timeout_s=timeout_s,
                cwd=str(cfg.get("cwd") or "") or None,
                json_output=bool(cfg.get("json_output", False)),
            )
        if kind == "openai":
            cfg = rec.get("openai") or {}
            return OpenAICompatCustomAdapter(
                name,
                base_url=str(cfg.get("base_url") or ""),
                api_key=self.store.api_key_of(rec),
                model=str(cfg.get("model") or ""),
                system_prompt=str(cfg.get("system_prompt") or ""),
                max_tokens=int(cfg.get("max_tokens") or 1024),
                timeout_s=timeout_s,
                enabled=enabled,
            )
        if kind == "bridge":
            cfg = rec.get("bridge") or {}
            return MailboxBridgeAdapter(
                name,
                str(self.bridge_root),
                str(rec.get("id") or ""),
                bridge_type=str(cfg.get("type") or "mcp_mailbox"),
                enabled=enabled,
                timeout_s=timeout_s,
            )
        return None

    def bridge_mcp_config(self, agent_id: str) -> dict[str, Any]:
        """生成给外部应用（Trae CN / Qoder 等）用的 MCP 配置片段。

        用当前运行 YoAi 的 Python 绝对路径 + 模块入口，外部应用无需额外安装任何东西；
        PYTHONPATH 指向 yoai 包所在目录，保证开发态与打包态都能 import。
        """
        try:
            import yoai
            pkg_parent = str(Path(yoai.__file__).resolve().parent.parent)
        except Exception:  # noqa: BLE001
            pkg_parent = ""
        entry: dict[str, Any] = {
            "command": sys.executable,
            "args": ["-m", "yoai.mcp.mailbox_server",
                     "--root", str(self.bridge_root), "--mailbox", agent_id],
        }
        if pkg_parent:
            entry["env"] = {"PYTHONPATH": pkg_parent}
        return {"mcpServers": {"yoai-mailbox": entry}}

    def reload(self) -> None:
        self._build_builtin()
        self._build_custom()

    # ---- 查询 ----
    def _is_builtin(self, agent_id: str) -> bool:
        return agent_id in self._builtin

    def get_adapter(self, agent_id: str) -> PeerAdapter | None:
        if agent_id in self._hidden:
            return None
        adapter = self._builtin.get(agent_id)
        if adapter is not None:
            return adapter
        return self._custom.get(agent_id)

    def get_public(self, agent_id: str) -> dict[str, Any] | None:
        for item in self._describe_all():
            if item["id"] == agent_id:
                return item
        return None

    def _describe_one(self, agent_id: str, adapter: PeerAdapter, kind: str) -> dict[str, Any]:
        hidden = agent_id in self._hidden
        enabled = bool(getattr(adapter, "enabled", True))
        try:
            available = bool(adapter.available())
        except Exception:  # noqa: BLE001
            available = False
        try:
            capabilities = list(adapter.capabilities())
        except Exception:  # noqa: BLE001
            capabilities = []
        item: dict[str, Any] = {
            "id": agent_id,
            "name": adapter.name,
            "kind": kind,
            "level": str(getattr(adapter, "level", "L0")),
            "enabled": enabled,
            "available": available,
            "hidden": hidden,
            "capabilities": capabilities,
            "timeout_s": float(getattr(adapter, "timeout_s", 60.0)),
        }
        if kind == "custom":
            rec = self.store.get_custom(agent_id) or {}
            if rec.get("kind") == "cli":
                cfg = rec.get("cli") or {}
                item["config"] = {
                    "command": list(cfg.get("command") or []),
                    "cwd": str(cfg.get("cwd") or ""),
                    "json_output": bool(cfg.get("json_output", False)),
                }
            elif rec.get("kind") == "openai":
                cfg = rec.get("openai") or {}
                item["config"] = {
                    "base_url": str(cfg.get("base_url") or ""),
                    "model": str(cfg.get("model") or ""),
                    "system_prompt": str(cfg.get("system_prompt") or ""),
                    "max_tokens": int(cfg.get("max_tokens") or 1024),
                    "api_key_set": bool(cfg.get("api_key_enc")),
                }
            elif rec.get("kind") == "bridge":
                cfg = rec.get("bridge") or {}
                item["config"] = {
                    "bridge_type": str(cfg.get("type") or "mcp_mailbox"),
                    "mcp": self.bridge_mcp_config(agent_id),
                }
            item["custom_kind"] = str(rec.get("kind") or "")
        return item

    def _describe_all(self, *, include_hidden: bool = True) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for aid, adapter in self._builtin.items():
            item = self._describe_one(aid, adapter, "builtin")
            if include_hidden or not item["hidden"]:
                out.append(item)
        for aid, adapter in self._custom.items():
            out.append(self._describe_one(aid, adapter, "custom"))
        return out

    def list_agents(self) -> list[dict[str, Any]]:
        """可见的外部智能体（不含隐藏的内置项）。"""
        return [item for item in self._describe_all(include_hidden=False)]

    def hidden_count(self) -> int:
        return len(self._hidden)

    # ---- 内置项操作 ----
    def rename_builtin(self, agent_id: str, display_name: str) -> None:
        if not self._is_builtin(agent_id):
            raise AgentConfigError("内置智能体不存在")
        self.store.set_builtin_override(agent_id, display_name=display_name)
        self.reload()

    def set_builtin_enabled(self, agent_id: str, enabled: bool) -> None:
        if not self._is_builtin(agent_id):
            raise AgentConfigError("内置智能体不存在")
        self.store.set_builtin_override(agent_id, enabled=bool(enabled))
        self.reload()

    def hide_builtin(self, agent_id: str) -> None:
        if not self._is_builtin(agent_id):
            raise AgentConfigError("内置智能体不存在")
        self.store.hide_builtin(agent_id)
        self.reload()

    def restore_builtins(self) -> int:
        count = self.store.restore_builtins()
        self.reload()
        return count

    # ---- 自定义智能体操作 ----
    def create_custom(self, payload: dict[str, Any]) -> dict[str, Any]:
        # 先校验并构建适配器，失败时 store 也不落盘
        rec = self.store.create_custom(payload)
        try:
            adapter = self._adapter_from_record(rec)
            if adapter is None:
                raise AgentConfigError("无法构建适配器，请检查配置")
        except Exception:
            self.store.delete_custom(rec["id"])
            raise
        self._build_custom()
        return self.get_public(rec["id"]) or self._describe_one(rec["id"], adapter, "custom")

    def update_custom(self, agent_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        rec = self.store.update_custom(agent_id, payload)
        adapter = self._adapter_from_record(rec)
        if adapter is None:
            raise AgentConfigError("无法构建适配器，请检查配置")
        self._build_custom()
        return self.get_public(agent_id) or self._describe_one(agent_id, adapter, "custom")

    def delete(self, agent_id: str) -> str:
        """删除：自定义项真删除；内置项隐藏（可恢复）。返回被删类型。"""
        if agent_id in self._custom:
            rec = self.store.get_custom(agent_id) or {}
            self.store.delete_custom(agent_id)
            if rec.get("kind") == "bridge":
                Mailbox(self.bridge_root).remove_agent(agent_id)
            self._build_custom()
            return "custom"
        if agent_id in self._builtin:
            self.hide_builtin(agent_id)
            return "builtin"
        raise AgentConfigError("外部智能体不存在")

    # ---- 测试 ----
    def test(self, agent_id: str) -> tuple[bool, str]:
        adapter = self.get_adapter(agent_id)
        if adapter is None:
            return False, "未找到该外部智能体"
        if not bool(getattr(adapter, "enabled", True)):
            return False, "已停用"
        if str(getattr(adapter, "level", "")) == "L1":
            return False, L1_TEST_DETAIL
        if isinstance(adapter, MailboxBridgeAdapter):
            return adapter.self_test()
        if not adapter.available():
            detail = "配置不完整或命令不可用"
            if isinstance(adapter, CliAgentAdapter):
                detail = f"命令不可用：{adapter.command_template[0] if adapter.command_template else '（空）'}"
            return False, detail
        result: AdapterResult = adapter.send(TEST_PROMPT)
        if result.ok:
            text = " ".join(result.text.split())
            if len(text) > 120:
                text = text[:120] + "…"
            return True, f"连接成功：{text}"
        return False, result.detail or "调用失败"

    def claim_bridge_replies(self) -> list[dict[str, Any]]:
        """领取信箱桥中尚未送回会话的回信（供 runtime 轮询）。"""
        return Mailbox(self.bridge_root).claim_replies()