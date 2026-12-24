"""真实工具发现目录（阶段 1.2）：替换原来的 `StaticCatalog([])` 空目录。

契约对齐 Core `yai_core.spi.discovery.ToolDiscovery`：
    async def discover(self, need: str, *, task: str, available: list[str]) -> list[ToolSpec]
    def list_discoverable(self) -> list[dict[str, str]]   # 可选：给路由层做零 LLM 成本预匹配

为什么模型之前调 `request_capability` 总回「未在宿主能力目录中找到匹配的工具」：
`agent.py` 之前传的是 `StaticCatalog([])`，目录永远为空，所有发现请求必然落空。

安全边界（发现 ≠ 执行豁免，所有已发现工具调用时仍过 Core PermissionPolicy）：
1. `agent.tool_filter(task)` 若显式返回白名单集合（非 None），候选必须与该允许集求交集；
2. 定时任务 / 业务任务等无人值守会话的 policy 标记了 `_yoai_strict_allowlist=True` 时，
   候选必须落在 `policy.allowed` 内；
3. `_skill_whitelist`（Skill 白名单）非 None 时同样求交集；
4. `kb_delete` 等破坏性工具不通过被动发现主动预装（确需时模型可在非白名单模式走正常路径）；
   子代理环境下额外排除 `spawn_agent` / `spawn_agents`；
5. 已在 `available`（本轮已注册）里的工具不重复返回。
"""
from __future__ import annotations

from typing import Any


def _first_line_summary(desc: str, limit: int = 48) -> str:
    s = " ".join(str(desc or "").split()).split("\n")[0].strip()
    return s[:limit]


class YoAiToolCatalog:
    """基于 YoAi 全量已编译工具表（`_all_tool_specs`）的安全检索目录。"""

    def __init__(self, agent: Any, *, limit: int = 4) -> None:
        self._agent = agent
        self._limit = max(1, min(12, int(limit)))

    # ── 安全过滤 ─────────────────────────────────────────────────────
    def _hard_allowed(self, task_text: str = "") -> set[str] | None:
        agent = self._agent
        allowed: set[str] | None = None

        policy = getattr(agent, "_policy", None)
        if getattr(policy, "_yoai_strict_allowlist", False) and hasattr(policy, "allowed"):
            allowed = set(getattr(policy, "allowed") or set())

        tf = getattr(agent, "tool_filter", None)
        if callable(tf):
            try:
                res = tf(task_text or getattr(agent, "_current_task_text", "") or "")
            except Exception:  # noqa: BLE001
                res = None
            if res is not None:
                tf_set = set(res)
                allowed = tf_set if allowed is None else (allowed & tf_set)

        skill = getattr(agent, "_skill_whitelist", None)
        if skill is not None:
            skill_set = set(skill)
            allowed = skill_set if allowed is None else (allowed & skill_set)
        return allowed

    def _forbidden(self) -> set[str]:
        agent = self._agent
        out = {"kb_delete"}  # 破坏性工具不经自动发现预装
        is_subagent = bool(getattr(agent, "_is_subagent", False) or getattr(agent, "_subagent_depth", 0))
        if is_subagent:
            try:
                from yoai.subagent import SUBAGENT_EXCLUDED_TOOLS
                out |= set(SUBAGENT_EXCLUDED_TOOLS)
            except Exception:  # noqa: BLE001
                out |= {"kb_write", "kb_delete"}
            out |= {"spawn_agent", "spawn_agents"}
        elif not bool(getattr(agent, "allow_subagents", True)):
            out |= {"spawn_agent", "spawn_agents"}
        return out

    def _pool_specs(self, task_text: str = "") -> list[Any]:
        agent = self._agent
        all_specs = list(getattr(agent, "_all_tool_specs", None) or [])
        allowed = self._hard_allowed(task_text)
        forbidden = self._forbidden()
        out = []
        for s in all_specs:
            name = getattr(s, "name", "")
            if not name or name in forbidden:
                continue
            if allowed is not None and name not in allowed:
                continue
            out.append(s)
        return out

    def _register_dynamic_memory(self, names: list[str]) -> None:
        """记入 `_dynamic_tools` 与当前 active whitelist，防止后续 `_apply_tool_filter` 重建时抹掉。"""
        agent = self._agent
        dyn = getattr(agent, "_dynamic_tools", None)
        if dyn is None:
            try:
                agent._dynamic_tools = set(names)
                dyn = agent._dynamic_tools
            except Exception:  # noqa: BLE001
                dyn = None
        if dyn is not None:
            dyn.update(names)
        active = getattr(agent, "_active_whitelist", None)
        if isinstance(active, set):
            active.update(names)

    # ── ToolDiscovery 契约 ───────────────────────────────────────────
    async def discover(
        self, need: str, *, task: str = "", available: list[str] | None = None
    ) -> list[Any]:
        from yoai.tool_resilience import search_tool_specs

        need_text = str(need or "").strip()
        task_text = str(task or "").strip()
        avail = {str(x) for x in (available or ())}
        # 已注册在 registry 的也排除（即使 Core 传入的 available 不完整）
        reg = getattr(getattr(self._agent, "core", None), "registry", None)
        if reg is not None and hasattr(reg, "has"):
            for s in list(getattr(self._agent, "_all_tool_specs", None) or []):
                try:
                    if reg.has(s.name):
                        avail.add(s.name)
                except Exception:  # noqa: BLE001
                    pass

        allowed_names = {s.name for s in self._pool_specs(task_text)}
        if not allowed_names:
            return []

        scores: dict[str, float] = {}
        for q in (need_text, task_text):
            if not q:
                continue
            for m in search_tool_specs(self._agent, q, limit=12):
                n = m["name"]
                if n not in allowed_names:
                    continue
                scores[n] = max(scores.get(n, 0.0), float(m.get("score") or 0.0))
            # 需求文本直接点出工具名时强加权（如 “kb_query” 或 “用 grep_search 查代码”）
            low_q = q.lower()
            for s in self._pool_specs(task_text):
                if s.name.lower() in low_q:
                    scores[s.name] = max(scores.get(s.name, 0.0), 120.0)

        ordered = sorted(
            ((n, sc) for n, sc in scores.items() if n not in avail),
            key=lambda kv: (-kv[1], kv[0]),
        )
        chosen_names = [n for n, _ in ordered[: self._limit]]
        if not chosen_names:
            return []

        self._register_dynamic_memory(chosen_names)
        by_name = {s.name: s for s in self._pool_specs(task_text)}
        return [by_name[n] for n in chosen_names if n in by_name]

    def list_discoverable(self) -> list[dict[str, str]]:
        reg = getattr(getattr(self._agent, "core", None), "registry", None)
        out: list[dict[str, str]] = []
        for s in self._pool_specs(getattr(self._agent, "_current_task_text", "") or ""):
            already = False
            if reg is not None and hasattr(reg, "has"):
                try:
                    already = bool(reg.has(s.name))
                except Exception:  # noqa: BLE001
                    already = False
            if already:
                continue
            out.append({"name": s.name, "summary": _first_line_summary(getattr(s, "description", ""))})
        out.sort(key=lambda d: d["name"])
        return out
