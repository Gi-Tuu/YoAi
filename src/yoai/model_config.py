"""桌面端模型网关配置（YoAi 侧，纯标准库）。

持久化位置：<data_dir>/model_config.json（与 config.json 同目录）
支持保存多个供应商档案（OpenCode 风格），并随时切换当前生效的供应商。
旧版单供应商配置（顶层扁平字段）会自动迁移成一个默认供应商，无需手动改文件。

安全约定：
- key 落本地配置文件（在 dist/output/ 下，已 gitignore），**不写日志、不回显**；
- 给前端的视图一律走 ``masked()``：key 只留前缀与后 4 位；
- 配置只在用户显式保存 / 切换时才注入 os.environ，进程重启后由 runtime 重新读取。
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_LOCK = threading.RLock()
_VALID_BACKENDS = {"openai", "responses"}
_FIELDS = ("backend", "base_url", "api_key", "model", "headers", "context_window")
# 多模型编排角色：main=主对话，其余留空表示跟随主对话（vision 留空表示不启用视觉网关）。
ROLE_KEYS = ("main", "compaction", "subagent", "vision")
_ROUTED_ROLES = ("compaction", "subagent", "vision")


def mask_key(key: str) -> str:
    """脱敏显示：sk-xxxx...abcd，只留前缀与后 4 位；空串原样返回。"""
    value = str(key or "")
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:3]}{'*' * 8}{value[-4:]}"


def _default_name(base_url: str, fallback: str = "供应商") -> str:
    host = urlparse(str(base_url or "")).netloc.strip()
    return host or fallback


def _parse_context_window(value: Any) -> int | str:
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return ""
    return n if n > 0 else ""


def _normalize_provider(item: dict[str, Any], index: int) -> dict[str, Any]:
    backend = str(item.get("backend", "") or "openai").strip().lower() or "openai"
    base_url = str(item.get("base_url", "") or "").strip()
    p: dict[str, Any] = {
        "id": str(item.get("id", "") or "").strip(),
        "name": str(item.get("name", "") or "").strip(),
        "backend": backend,
        "base_url": base_url,
        "api_key": str(item.get("api_key", "") or ""),
        "model": str(item.get("model", "") or "").strip(),
        "context_window": _parse_context_window(item.get("context_window", "")),
        "headers": item.get("headers") if isinstance(item.get("headers"), dict) else {},
    }
    if not p["id"]:
        p["id"] = "default" if index == 0 else f"p-{index + 1}"
    if not p["name"]:
        p["name"] = _default_name(base_url, f"供应商 {index + 1}")
    return p


def _configured(p: dict[str, Any] | None) -> bool:
    return bool(p and p.get("base_url") and p.get("api_key") and p.get("model"))


class ModelConfig:
    def __init__(self, data_dir: Path | str) -> None:
        self.path = Path(data_dir) / "model_config.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # ---- 读写与规范化 -------------------------------------------------

    def _read_raw(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        with _LOCK:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}

    def load(self) -> dict[str, Any]:
        """读原始配置（保持旧字段在顶层，兼容既有调用方）。"""
        return self._read_raw()

    def _normalized(self, raw: dict[str, Any] | None = None) -> dict[str, Any]:
        data = dict(self._read_raw() if raw is None else raw)
        providers: list[dict[str, Any]] = []
        seen: set[str] = set()
        raw_list = data.get("providers")
        if isinstance(raw_list, list):
            for i, item in enumerate(raw_list):
                if not isinstance(item, dict):
                    continue
                p = _normalize_provider(item, i)
                base_id = p["id"]
                n = 2
                while p["id"] in seen:
                    p["id"] = f"{base_id}-{n}"
                    n += 1
                seen.add(p["id"])
                providers.append(p)
        # 旧版单供应商文件：把顶层配置迁移成默认供应商
        if not providers and any(data.get(k) for k in ("base_url", "api_key", "model")):
            migrated = _normalize_provider({
                "id": "default",
                "name": data.get("name") or _default_name(data.get("base_url", ""), "默认供应商"),
                **{k: data.get(k, "") for k in _FIELDS},
            }, 0)
            providers = [migrated]

        active_id = str(data.get("active_id", "") or "").strip()
        if providers and active_id not in {p["id"] for p in providers}:
            active_id = providers[0]["id"]
        if not providers:
            active_id = ""
        data["providers"] = providers
        data["active_id"] = active_id
        active = self._find(providers, active_id) if active_id else None
        if active is not None:
            for k in _FIELDS:
                data[k] = active.get(k, "")
            data["name"] = active.get("name", "")
        else:
            for k in _FIELDS:
                data.setdefault(k, "" if k != "headers" else {})
        # 多模型编排：角色引用与回退链白名单化，删掉供应商后旧引用自动失效。
        provider_ids = {p["id"] for p in providers}
        raw_roles = data.get("roles") if isinstance(data.get("roles"), dict) else {}
        roles: dict[str, str] = {}
        for role in ROLE_KEYS:
            if role == "main":
                roles[role] = active_id
                continue
            pid = str(raw_roles.get(role, "") or "").strip()
            roles[role] = pid if pid in provider_ids else ""
        raw_fallback = data.get("fallback_ids")
        fallback_ids: list[str] = []
        if isinstance(raw_fallback, list):
            for item in raw_fallback:
                pid = str(item or "").strip()
                if pid and pid in provider_ids and pid != active_id and pid not in fallback_ids:
                    fallback_ids.append(pid)
        data["roles"] = roles
        data["fallback_ids"] = fallback_ids
        return data

    @staticmethod
    def _find(providers: list[dict[str, Any]], provider_id: str) -> dict[str, Any] | None:
        return next((p for p in providers if p["id"] == provider_id), None)

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _sync_active(data: dict[str, Any], active: dict[str, Any] | None) -> None:
        if active is None:
            data["active_id"] = ""
            for k in _FIELDS:
                data[k] = {} if k == "headers" else ""
            data["name"] = ""
            if isinstance(data.get("roles"), dict):
                data["roles"]["main"] = ""
            return
        data["active_id"] = active["id"]
        if isinstance(data.get("roles"), dict):
            data["roles"]["main"] = active["id"]
        for k in _FIELDS:
            data[k] = active.get(k, {} if k == "headers" else "")
        data["name"] = active.get("name", "")

    @staticmethod
    def _apply_patch(target: dict[str, Any], patch: dict[str, Any]) -> None:
        current_key = str(target.get("api_key", "") or "")
        for k in (*_FIELDS, "name"):
            if k not in patch:
                continue
            v = patch[k]
            if k == "api_key":
                text = str(v or "").strip()
                # 空串 / 脱敏串都表示“用户没改 key”，保留已保存的真 key
                if not text or text == mask_key(current_key):
                    continue
                if current_key and "***" in text:
                    continue
                target[k] = text
                continue
            if k == "context_window":
                target[k] = _parse_context_window(v)
                continue
            if k == "headers":
                target[k] = v if isinstance(v, dict) else {}
                continue
            if k == "backend":
                target[k] = str(v or "").strip().lower()
                continue
            target[k] = str(v or "").strip()

    @staticmethod
    def _validate(p: dict[str, Any]) -> None:
        backend = str(p.get("backend", "")).strip().lower()
        if backend and backend not in _VALID_BACKENDS:
            raise ValueError(f"不支持的后端：{backend}")
        if not backend:
            p["backend"] = "openai"
        base_url = str(p.get("base_url", "") or "").strip()
        if not p.get("name"):
            p["name"] = _default_name(base_url, "供应商")

    # ---- 旧接口：保存当前生效配置（保持兼容） -------------------------

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        """保存当前生效供应商的配置。key 为空 / 脱敏串时保留旧值。"""
        with _LOCK:
            data = self._normalized()
            providers = data["providers"]
            active = self._find(providers, data["active_id"]) if data["active_id"] else None
            if active is None:
                active = _normalize_provider({"id": "default", "name": "默认供应商"}, len(providers))
                providers.append(active)
            self._apply_patch(active, patch)
            self._validate(active)
            self._sync_active(data, active)
            self._write(data)
            return data

    # ---- 多供应商档案 -------------------------------------------------

    def save_provider(self, patch: dict[str, Any], provider_id: str = "",
                      activate: bool = True) -> dict[str, Any]:
        """新增或更新一个供应商档案；默认保存后立即设为当前。"""
        with _LOCK:
            data = self._normalized()
            providers = data["providers"]
            pid = str(provider_id or "").strip()
            target = self._find(providers, pid)
            if target is None:
                existing_ids = {p["id"] for p in providers}
                if not pid or pid in existing_ids:
                    pid = f"p-{uuid.uuid4().hex[:8]}"
                target = _normalize_provider({
                    "id": pid,
                    "name": str(patch.get("name", "") or "").strip()
                    or _default_name(patch.get("base_url", ""), f"供应商 {len(providers) + 1}"),
                }, len(providers))
                providers.append(target)
            self._apply_patch(target, patch)
            self._validate(target)
            if activate or not data["active_id"]:
                active: dict[str, Any] | None = target
            else:
                active = self._find(providers, data["active_id"]) or target
            self._sync_active(data, active)
            self._write(data)
            return data

    def switch_provider(self, provider_id: str) -> dict[str, Any]:
        """切换当前生效的供应商。"""
        with _LOCK:
            data = self._normalized()
            target = self._find(data["providers"], str(provider_id or "").strip())
            if target is None:
                raise ValueError("供应商不存在")
            self._sync_active(data, target)
            self._write(data)
            return data

    def delete_provider(self, provider_id: str) -> dict[str, Any]:
        """删除供应商；若删的是当前供应商，则自动切到剩下的第一个。"""
        with _LOCK:
            data = self._normalized()
            pid = str(provider_id or "").strip()
            target = self._find(data["providers"], pid)
            if target is None:
                raise ValueError("供应商不存在")
            data["providers"] = [p for p in data["providers"] if p["id"] != pid]
            for role in _ROUTED_ROLES:
                if data["roles"].get(role) == pid:
                    data["roles"][role] = ""
            data["fallback_ids"] = [x for x in data["fallback_ids"] if x != pid]
            if data["active_id"] == pid:
                next_active = data["providers"][0] if data["providers"] else None
                self._sync_active(data, next_active)
            else:
                active = self._find(data["providers"], data["active_id"])
                self._sync_active(data, active)
            self._write(data)
            return data

    # ---- 多模型编排：角色分工 + 回退链 --------------------------------

    def save_routing(self, roles: dict[str, Any] | None = None,
                     fallback_ids: list[Any] | None = None) -> dict[str, Any]:
        """保存角色分工与主模型故障回退顺序。

        roles 只需传 compaction/subagent/vision；main 恒等于 active_id。
        fallback_ids 只保留存在、已配置且不是当前主供应商的档案，顺序即尝试顺序。
        """
        with _LOCK:
            data = self._normalized()
            provider_ids = {p["id"] for p in data["providers"]}
            if isinstance(roles, dict):
                for role in _ROUTED_ROLES:
                    if role in roles:
                        pid = str(roles.get(role, "") or "").strip()
                        data["roles"][role] = pid if pid in provider_ids else ""
            data["roles"]["main"] = data["active_id"]
            if fallback_ids is not None:
                ordered: list[str] = []
                if isinstance(fallback_ids, (list, tuple)):
                    for item in fallback_ids:
                        pid = str(item or "").strip()
                        if (pid and pid in provider_ids and pid != data["active_id"]
                                and pid not in ordered):
                            ordered.append(pid)
                data["fallback_ids"] = ordered
            self._write(data)
            return data

    def routing(self) -> dict[str, Any]:
        """运行时用的路由表：每个角色 → 按尝试顺序排列的 provider id 列表。"""
        data = self._normalized()
        valid = [p["id"] for p in data["providers"] if _configured(p)]
        valid_set = set(valid)
        active = data["active_id"] if data["active_id"] in valid_set else ""
        fallback = [pid for pid in data["fallback_ids"]
                    if pid in valid_set and pid != active]
        routes: dict[str, list[str]] = {}
        for role in ROLE_KEYS:
            first = data["roles"].get(role, "")
            if role == "vision":
                if not first:
                    routes[role] = []
                    continue
            if role == "main":
                routes[role] = ([active] if active else []) + [
                    pid for pid in fallback if pid != active
                ]
                continue
            chain: list[str] = []
            if first in valid_set:
                chain.append(first)
            elif active:
                chain.append(active)
            for pid in fallback + ([active] if active else []):
                if pid in valid_set and pid not in chain:
                    chain.append(pid)
            routes[role] = chain
        return {
            "roles": dict(data["roles"]),
            "fallback_ids": list(data["fallback_ids"]),
            "routes": routes,
            "providers": data["providers"],
            "active_id": active,
        }

    def route_for_role(self, role: str) -> list[str]:
        return list(self.routing().get("routes", {}).get(str(role or "main"), []))

    def resolve_key(self, provider_id: str | None, api_key: str = "") -> str:
        """测试连接用：把空串 / 脱敏串还原成 provider 已保存的真 key。

        provider_id=None 表示兼容旧调用（取当前生效供应商）；
        provider_id="" 表示新增供应商，没有可复用的旧 key。
        """
        data = self._normalized()
        providers = data["providers"]
        if provider_id is None:
            target = self._find(providers, data["active_id"]) if data["active_id"] else None
        else:
            target = self._find(providers, str(provider_id or "").strip())
        value = str(api_key or "").strip()
        if target is None:
            # 新增供应商：没有旧 key 可复用；脱敏串不能当成真 key
            return "" if not value or "***" in value else value
        existing = str(target.get("api_key", "") or "")
        if not value or value == mask_key(existing) or "***" in value:
            return existing
        return value

    # ---- 视图与生效 ---------------------------------------------------

    def clear(self) -> None:
        with _LOCK:
            if self.path.exists():
                self.path.unlink()

    @staticmethod
    def _public_provider(p: dict[str, Any], active_id: str) -> dict[str, Any]:
        return {
            "id": p["id"],
            "name": p.get("name", ""),
            "backend": p.get("backend", "openai"),
            "base_url": p.get("base_url", ""),
            "api_key": mask_key(str(p.get("api_key", ""))),
            "model": p.get("model", ""),
            "context_window": p.get("context_window", ""),
            "headers": p.get("headers") or {},
            "configured": _configured(p),
            "active": p["id"] == active_id,
        }

    def masked(self) -> dict[str, Any]:
        """给前端的安全视图：所有 key 只留后 4 位，并附带供应商列表。"""
        data = self._normalized()
        active = self._find(data["providers"], data["active_id"]) if data["active_id"] else None
        out: dict[str, Any] = {
            k: (active or {}).get(k, "" if k != "headers" else {})
            for k in ("backend", "base_url", "model", "context_window")
        }
        out["api_key"] = mask_key(str((active or {}).get("api_key", "")))
        out["headers"] = (active or {}).get("headers") or {}
        out["name"] = (active or {}).get("name", "")
        out["configured"] = _configured(active)
        out["active_id"] = data["active_id"]
        out["providers"] = [self._public_provider(p, data["active_id"])
                            for p in data["providers"]]
        out["roles"] = dict(data["roles"])
        out["fallback_ids"] = list(data["fallback_ids"])
        return out

    def apply_to_env(self) -> None:
        """把当前生效供应商注入 os.environ（仅当前进程内存，不落盘、不回显）。"""
        data = self._normalized()
        active = self._find(data["providers"], data["active_id"]) if data["active_id"] else None
        if active is None:
            if not data["providers"] and self.path.exists():
                for k in ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL",
                          "YOAI_RESPONSES_BASE_URL", "YOAI_RESPONSES_API_KEY",
                          "YOAI_RESPONSES_MODEL", "YOAI_RESPONSES_HEADERS",
                          "YOAI_MODEL_BACKEND", "YOAI_MODEL_CONTEXT_WINDOW",
                          "YOAI_VISION_BASE_URL", "YOAI_VISION_API_KEY",
                          "YOAI_VISION_MODEL"):
                    os.environ.pop(k, None)
            return
        # 角色「视觉」单独注入 YOAI_VISION_*，供 computer_agent 的视觉通道使用。
        vision_id = data["roles"].get("vision", "")
        vision = self._find(data["providers"], vision_id) if vision_id else None
        v_base = str((vision or {}).get("base_url", "")).strip()
        v_key = str((vision or {}).get("api_key", "")).strip()
        v_model = str((vision or {}).get("model", "")).strip()
        if vision is not None and _configured(vision):
            os.environ["YOAI_VISION_BASE_URL"] = v_base
            os.environ["YOAI_VISION_API_KEY"] = v_key
            os.environ["YOAI_VISION_MODEL"] = v_model
        else:
            for k in ("YOAI_VISION_BASE_URL", "YOAI_VISION_API_KEY",
                      "YOAI_VISION_MODEL"):
                os.environ.pop(k, None)
        backend = str(active.get("backend", "openai")).strip().lower() or "openai"
        base = str(active.get("base_url", "")).strip()
        key = str(active.get("api_key", "")).strip()
        model = str(active.get("model", "")).strip()
        if not (base and key and model):
            return
        # 可选：模型上下文窗口（token）→ 注入 YOAI_MODEL_CONTEXT_WINDOW，供压缩预算对齐
        cw = _parse_context_window(active.get("context_window", ""))
        if cw:
            os.environ["YOAI_MODEL_CONTEXT_WINDOW"] = str(cw)
        else:
            os.environ.pop("YOAI_MODEL_CONTEXT_WINDOW", None)
        if backend == "responses":
            os.environ["YOAI_RESPONSES_BASE_URL"] = base
            os.environ["YOAI_RESPONSES_API_KEY"] = key
            os.environ["YOAI_RESPONSES_MODEL"] = model
            headers = active.get("headers") or {}
            if isinstance(headers, dict) and headers:
                os.environ["YOAI_RESPONSES_HEADERS"] = ",".join(
                    f"{k}={v}" for k, v in headers.items()
                )
            else:
                os.environ.pop("YOAI_RESPONSES_HEADERS", None)
            os.environ["YOAI_MODEL_BACKEND"] = "responses"
            for k in ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL"):
                os.environ.pop(k, None)
        else:
            os.environ["YOAI_BASE_URL"] = base
            os.environ["YOAI_API_KEY"] = key
            os.environ["YOAI_MODEL"] = model
            os.environ.pop("YOAI_MODEL_BACKEND", None)
            for k in ("YOAI_RESPONSES_BASE_URL", "YOAI_RESPONSES_API_KEY",
                      "YOAI_RESPONSES_MODEL", "YOAI_RESPONSES_HEADERS"):
                os.environ.pop(k, None)