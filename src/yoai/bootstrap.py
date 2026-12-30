"""YoAi 桌面 runtime 的 agent 组装层（不依赖任何 UI 框架）。

从旧 PySide6 端 yoai/desktop/app.py 提取——Tauri runtime 与未来宿主共用。
只组装 YoAiAgent，不改内核。
"""

from __future__ import annotations

import os
from pathlib import Path


"""权限档位：UI 四档 → Core AllowlistPolicy（内核零改动、热切换只改属性）。

- full     允许完全访问：mode=allow_all，所有工具自动执行
- smart    智能访问（默认）：mode=auto + 白名单，只读/记忆类自动、写类弹窗
- manual   手批访问：mode=auto + 空白名单，每个工具都弹窗确认
- readonly 只读访问：mode=deny_all + 只读白名单，写类工具直接拒绝（不弹窗）；
           给「只读调研」类任务系统的保证，而不是靠任务文本约束模型
"""
PERMISSION_LEVELS = ("full", "smart", "manual", "readonly")


def apply_permission_level(policy: Any, level: str) -> str:
    """就地改 policy 的 mode/allowed（与 Core executor 共享同一对象引用）。"""
    from yai_core.policy import AllowlistPolicy

    if level not in PERMISSION_LEVELS:
        return f"未知权限档位: {level}"
    if not isinstance(policy, AllowlistPolicy):
        return "当前策略不支持档位切换"
    if level == "full":
        policy.mode = "allow_all"
        policy.allowed = set()
    elif level == "smart":
        policy.mode = "auto"
        policy.allowed = set(_SMART_ALLOWED)
    elif level == "readonly":
        policy.mode = "deny_all"
        policy.allowed = set(_READONLY_ALLOWED)
    else:  # manual
        policy.mode = "auto"
        policy.allowed = set()
    return ""


_SMART_ALLOWED = {
    "memory_query", "list_goals",
    "file_list", "file_read", "web_search", "web_fetch", "open_url",
    "remember_event", "remember_fact", "create_goal", "complete_goal",
    "set_goal_status", "update_goal_steps",
    "now", "list_tools", "find_tools", "load_tools",
    "task_plan_update", "get_task_plan",
    "file_ro_inspect",
    "proj_inspect",
    # 代码工具只读四件套自动放行（与 code_tools.CODE_READONLY_TOOL_NAMES 同步，
    # 有守护测试）；patch_text（写）/run_tests（执行代码）不进白名单 → 弹窗确认
    "grep_search", "glob_files", "git_inspect", "file_outline",
    "search_symbols", "find_references", "lsp",
    "schedule_query",   # 只读；schedule_create/cancel/toggle/run_now 弹窗
    # 电脑操作感知类只读自动放行；执行类（computer_action/computer_batch）
    # 永不自动放行 → 弹窗确认；blender_run/blender_render 执行代码 → 弹窗确认
    "computer_inspect",
    "blender_inspect",
    # office_doc 写落点严格限制在工作区/项目根、默认不覆盖已有文件，自动放行；
    # browser_ctl 不进 allowed，由 OfficeBrowserAllowlistPolicy 按 action 放行只读、确认点击/输入。
    "office_doc",
    # 私人工作台纯只读查询自动放行（钥匙只返回掩码，不泄露明文）
    "workbench_query",
    # 外部服务连接器纯只读查询（Token 只读加密存储且不返回明文）自动放行
    "connector_query",
}

# readonly 档白名单：纯只读（查记忆/目标/文件/项目/定时、联网检索、读挂载目录）。
# 刻意不含：记忆与目标写入（remember_*/create_goal/...）、文件与项目写、删除、
# shell、定时任务变更、open_url（会拉起外部程序，有系统侧副作用）。
_READONLY_ALLOWED = {
    "memory_query", "list_goals",
    "file_list", "file_read", "web_search", "web_fetch",
    "now", "list_tools", "find_tools", "get_task_plan",
    "file_ro_inspect",
    "proj_inspect",
    "grep_search", "glob_files", "git_inspect", "file_outline",   # 代码搜索/只读 git
    "search_symbols", "find_references", "lsp",
    "schedule_query",
    # 电脑/Blender 只读感知进只读档；执行类不在只读档（直接拒绝）
    "computer_inspect",
    "blender_inspect",
    # 私人工作台只读查询（便利贴/备忘/钥匙掩码/仓库流量）
    "workbench_query",
    # 外部服务连接器只读查询（GitHub 仓库/issue/PR/CI/代码读取）
    "connector_query",
}

# 公开只读集合：验收器判「只读工具收据 unknown」时共用同一份名单（只读无副作用，
# handler 抛错即确定失败），避免权限与验收两处各维护一张表、迟早对不齐。
READONLY_ALLOWED = frozenset(_READONLY_ALLOWED)


def permission_level_of(policy: Any) -> str:
    """从当前 policy 反推档位（用于 UI 显示）。"""
    from yai_core.policy import AllowlistPolicy
    if not isinstance(policy, AllowlistPolicy):
        return "smart"
    if policy.mode == "allow_all":
        return "full"
    if policy.mode == "deny_all":
        return "readonly"
    if policy.mode == "auto" and policy.allowed:
        return "smart"
    return "manual"


def agent_kwargs(data_dir=None, *, channel=None, auto_approve: bool = False) -> dict:
    """桌面端 agent 构造参数：实操工具默认开，YOAI_BUILTIN_TOOLS=0 可关。

    会话里的 agent 由 SessionManager 创建，必须在这里显式传——
    只在外层构造处传对 session 路径无效（2026-11-24 实测 bug）。
    """
    enable = os.environ.get("YOAI_BUILTIN_TOOLS", "1") != "0"
    kwargs = {"builtin_tools": enable}

    # 任务级预算（2026-12-27 改造）：默认「长任务不限预算」不装 Core 硬熔断器，超预算只做 UI
    # 软提醒；用户关掉「不限预算」或显式设 YOAI_TASK_BUDGET_TOKENS 等环境变量时才启用硬上限。
    # 防死循环由 runtime 侧的相同调用连续次数保险丝负责。
    def _env_int(name: str, default: int) -> int:
        try:
            return max(0, int(os.environ.get(name, str(default)).strip()))
        except ValueError:
            return default

    from yoai.task_budget_policy import build_hard_budget
    _hard_budget = build_hard_budget(data_dir)
    if _hard_budget is not None:
        kwargs["budget"] = _hard_budget
    _tool_timeout = _env_int("YOAI_TOOL_TIMEOUT_S", 0)
    if _tool_timeout > 0:
        kwargs["tool_timeout"] = float(_tool_timeout)
    if data_dir is not None and enable:
        kwargs["workspace_root"] = Path(data_dir) / "workspace"
        # 搜索配置根目录显式下发，避免会话级 data_dir（sessions/shared、项目 memory）覆盖
        kwargs["search_data_dir"] = Path(data_dir)
    # 只读挂载扩展目录（AI 调试宿主项目用）：YOAI_READONLY_ROOTS，路径分隔符
    # 用 os.pathsep（Windows 是分号）。默认不挂载，行为与旧版一致。
    readonly_raw = os.environ.get("YOAI_READONLY_ROOTS", "").strip()
    if readonly_raw and enable:
        roots = [r for r in (s.strip() for s in readonly_raw.split(os.pathsep)) if r]
        if roots:
            kwargs["readonly_roots"] = roots

    # 权限档位优先级：用户 UI 设置（config.json） > 环境变量 > 默认 smart。
    # 必须在构造时生效——切会话时 SessionManager 会重建 agent。
    from yoai.user_config import UserConfig
    from yai_core.policy import AllowlistPolicy
    level = UserConfig(data_dir).permission_level() if data_dir is not None else ""
    env_mode = os.environ.get("YOAI_PERMISSION_MODE", "").strip().lower()
    if level == "readonly":
        # 用户显式选的只读档优先于环境变量（UI 设置 > 环境变量）：白名单外一律拒绝
        from yoai.tools_office import OfficeBrowserAllowlistPolicy
        kwargs["policy"] = OfficeBrowserAllowlistPolicy(
            mode="deny_all", allowed=set(_READONLY_ALLOWED))
        if channel is not None:
            kwargs["channel"] = channel
        return kwargs
    if level == "full" or auto_approve or env_mode == "allow_all":
        from yoai.tools_office import OfficeBrowserAllowlistPolicy
        kwargs["policy"] = OfficeBrowserAllowlistPolicy(mode="allow_all")
        if channel is not None:
            kwargs["channel"] = channel
        return kwargs
    if level == "manual":
        from yoai.tools_office import OfficeBrowserAllowlistPolicy
        kwargs["policy"] = OfficeBrowserAllowlistPolicy(mode="auto", allowed=set())
        if channel is not None:
            kwargs["channel"] = channel
        return kwargs
    readonly_and_internal = {
        "memory_query", "list_goals",
        "kb_query",
        "file_list", "file_read", "web_search", "web_fetch", "open_url",
        "remember_event", "remember_fact", "create_goal", "complete_goal",
        # 目标状态 / 步骤更新：只改目标元数据，不删数据 → 自动放行
        "set_goal_status", "update_goal_steps",
        "now", "list_tools",
        "file_ro_inspect",
        # 项目读工具自动放行；proj_write/proj_patch 是写操作，不进白名单 → 弹窗确认
        "proj_inspect",
        "grep_search", "glob_files", "git_inspect", "file_outline",
        "search_symbols", "find_references", "lsp",
        # 定时任务：只读的进白名单；建 / 删 / 暂停 / 立即运行都会持久化自主行为 → 弹窗确认
        "schedule_query",
        # 电脑操作 / Blender 只读感知自动放行；执行类（computer_action/computer_batch/
        # blender_run/blender_render）不进白名单 → 弹窗确认
        "computer_inspect",
        "blender_inspect",
        # Office/PDF 处理自动放行（沙盒内写入、默认不覆盖已有文件）；browser_ctl 由策略类按 action 区分
        "office_doc",
        # 私人工作台只读查询自动放行；workbench_action 由 OfficeBrowserAllowlistPolicy 按 action 区分
        "workbench_query",
        # 外部服务连接器只读查询自动放行；connector_action 写操作按风险分级确认
        "connector_query",
        # forget_fact / forget_event 是删除操作、shell_run 可执行命令：
        # 不进白名单，auto 档每次弹窗确认（默认拒绝）
    }
    from yoai.tools_office import OfficeBrowserAllowlistPolicy
    kwargs["policy"] = OfficeBrowserAllowlistPolicy(allowed=readonly_and_internal, mode="auto")
    if channel is not None:
        kwargs["channel"] = channel
    return kwargs


def _model_config_dir(data_dir=None):
    from pathlib import Path
    if data_dir is not None:
        return Path(data_dir)
    env_dir = os.environ.get("YOAI_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    from yoai.agent import _default_data_dir
    return _default_data_dir()


def _find_saved_provider(data_dir, provider_id: str) -> dict | None:
    from yoai.model_config import ModelConfig
    try:
        raw = ModelConfig(_model_config_dir(data_dir)).load()
    except Exception:  # noqa: BLE001 - 配置文件异常不阻断模型列表
        return None
    for p in raw.get("providers") or []:
        if isinstance(p, dict) and str(p.get("id", "")) == provider_id:
            return p
    return None


def available_main_models(data_dir=None) -> dict[str, str]:
    from yoai.models import OpenAICompatAdapter, ResponsesAdapter
    from yoai.models.core_anthropic_provider import core_anthropic_available
    from yoai.model_config import ModelConfig

    choices = {}
    responses = ResponsesAdapter()
    if responses.available():
        choices["responses"] = os.environ.get("YOAI_RESPONSES_MODEL", "Responses API")
    adapter = OpenAICompatAdapter()
    if adapter.available():
        choices["openai"] = resolve_model_name(adapter)
    if core_anthropic_available():
        choices["anthropic"] = os.environ["ANTHROPIC_MODEL"].strip()

    # 把已保存但未在当前 openai 槽位展示的供应商档案也加进下拉列表，
    # 避免切换激活供应商后旧模型从快速选择列表里“消失”。
    try:
        cfg_dir = _model_config_dir(data_dir)
        raw = ModelConfig(cfg_dir).load()
        active_pid = str(raw.get("active_id", "") or "")
        seen_labels = set(choices.values())
        for p in raw.get("providers") or []:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id", "") or "").strip()
            model_name = str(p.get("model", "") or "").strip()
            if not pid or not model_name or not str(p.get("base_url", "") or "").strip():
                continue
            if pid == active_pid or model_name in seen_labels:
                continue
            key = f"provider:{pid}"
            choices[key] = model_name
            seen_labels.add(model_name)
    except Exception:  # noqa: BLE001 - 读取已存档案失败不影响原有槽位
        pass

    choices["demo"] = "离线 Demo"
    return choices


def _reask_kw(enabled: bool) -> dict:
    """默认开启时不传新关键字参数，兼容只接受旧签名的 provider/mock 子类。"""
    return {} if enabled else {"reask_on_stall": False}


def _env_reask_on_stall(profile: dict | None = None) -> bool:
    """reask_on_stall 默认开启；档案 reask_on_stall 或环境变量 YOAI_REASK_ON_STALL 可显式关闭。"""
    val = profile.get("reask_on_stall") if isinstance(profile, dict) and "reask_on_stall" in profile else os.environ.get("YOAI_REASK_ON_STALL", True)
    if isinstance(val, str):
        return val.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(val)

def build_main_model(data_dir=None, *, model_id: str = ""):
    """主对话模型：真实网关优先，不可用时降级 DemoModel（离线可跑）。

    返回 (provider, archive)：archive 供证据记录 expert 身份与父节点对照。
    """
    from yoai.demo_model import DemoModel
    from yoai.models import (
        OpenAICompatAdapter, GatewayModelProvider, ExpertModelProvider, ResponsesAdapter,
    )
    from yoai.models.core_anthropic_provider import (
        CoreAnthropicModelProvider, core_anthropic_available,
    )
    from yoai.evolution import EvolutionArchive, ExpertRouter, ExpertSpec

    base = None
    if model_id.startswith("provider:"):
        pid = model_id.split(":", 1)[1].strip()
        p = _find_saved_provider(data_dir, pid) or {}
        if str(p.get("base_url", "") or "").strip() and str(p.get("model", "") or "").strip():
            try:
                from yoai.models import OpenAICompatAdapter
                adapter = OpenAICompatAdapter(
                    name=str(p.get("name") or pid or "OpenAI 兼容网关"),
                    provider_config=p,
                )
                if adapter.available():
                    gateway = GatewayModelProvider(adapter, **_reask_kw(_env_reask_on_stall(p)))
                    gateway.provider_id = pid
                    gateway.provider_label = str(p.get("name") or pid)
                    gateway.model_name_hint = str(p.get("model") or "")
                    base = gateway
            except Exception:  # noqa: BLE001 - 指定档案不可用则回落默认构建
                base = None
    # R6 后新增：responses wire API（如 openminds.one 一类只支持 Codex/Claude/Gemini
    # CLI 协议的服务）。默认仍走 .env 里的 OpenAI 兼容网关；显式 YOAI_MODEL_BACKEND=responses 或
    # model_id="responses" 才启用，随时可回退。
    backend = os.environ.get("YOAI_MODEL_BACKEND", "").strip().lower()
    responses = ResponsesAdapter()
    if base is None and (backend == "responses" or model_id == "responses") and responses.available():
        base = GatewayModelProvider(responses, **_reask_kw(_env_reask_on_stall()))
    if base is None and model_id == "anthropic" and core_anthropic_available():
        # Anthropic 兼容网关（DeepSeek）：走 Core 官方 AnthropicProvider。
        # 协议翻译/thinking 回传/prompt cache 由 Core 维护；异常降级与
        # stall 重试由 CoreAnthropicModelProvider 包装保留（2026-11-24 迁移）。
        # 2026-12-10 修复：原代码把此分支挂在 `if base is None` 的 elif 上，
        # 导致显式选 anthropic 时反而走不到（base 已由 responses 分支设置）。
        base = CoreAnthropicModelProvider()
    if base is None:
        adapter = OpenAICompatAdapter()
        if model_id in ("", "openai") and adapter.available():
            # OpenAI 兼容网关：仍走自写适配器桥接
            base = GatewayModelProvider(adapter, **_reask_kw(_env_reask_on_stall()))
    if base is None:
        base = DemoModel()

    if hasattr(base, "ledger_path"):
        base.provider_id = getattr(base, "provider_id", "") or "main_gateway"
        base.ledger_path = Path(data_dir) / "runs" / "model_calls.jsonl" if data_dir else None

    # 进化档案 + 节能路由：给主对话一个"谁执行"的真实决策
    return _wrap_expert_provider(base, data_dir)


def _wrap_expert_provider(base, data_dir=None):
    """给任意 ModelProvider 套上进化档案 + 节能路由包装（主/编排路径共用）。"""
    from yoai.evolution import EvolutionArchive, ExpertRouter, ExpertSpec
    from yoai.models import ExpertModelProvider
    from yoai.agent import _default_data_dir
    archive = EvolutionArchive(
        (data_dir or _default_data_dir()) / "evolution" / "evolution.json",
        dependencies={"yoai": "phase1.5"},
    )
    if archive.root is None:
        archive.create_root("通用根", ExpertSpec())
    # R6.2：只在显式 YOAI_ROUTER=ts 时才构建画像并注入 router；
    # 默认关时下面两行不执行，路由行为与旧版逐字一致（零额外 IO）。
    profiles = None
    from yoai.evolution.thompson import thompson_enabled
    if thompson_enabled():
        try:
            from yoai.evidence import EvidenceStore, FeedbackStore
            from yoai.evolution import build_capability_profiles
            root_dir = data_dir or _default_data_dir()
            ev = EvidenceStore(root_dir / "evidence" / "evidence.json")
            fb = FeedbackStore(root_dir)
            profiles = build_capability_profiles(archive, ev, fb)
        except Exception:  # noqa: BLE001 - 画像失败不应阻断对话；路由回退旧逻辑
            profiles = None
    router = ExpertRouter(archive, profiles=profiles)
    return ExpertModelProvider(base, router, archive), archive


def build_orchestrated_model(data_dir=None, *, model_id: str = "", **router_kwargs):
    """多模型编排主模型：角色分工 + 故障转移路由器 + 进化专家包装。

    返回 (provider, archive, router)。没有可用的编排供应商（例如 model_id=demo、
    未配置任何供应商或路由表为空）时，自动退回旧的 build_main_model 行为。
    """
    from yoai.agent import _default_data_dir
    if model_id == "demo":
        provider, archive = build_main_model(data_dir, model_id=model_id)
        return provider, archive, None
    from yoai.model_failover import build_router_from_config
    root_dir = data_dir or _default_data_dir()
    try:
        router_model = build_router_from_config(root_dir, **router_kwargs)
    except Exception:  # noqa: BLE001 - 编排配置坏了不能拖垮启动，退回旧单供应商路径
        router_model = None
    if router_model is None:
        provider, archive = build_main_model(data_dir, model_id=model_id)
        return provider, archive, None
    provider, archive = _wrap_expert_provider(router_model, data_dir)
    return provider, archive, router_model


def resolve_model_name(provider) -> str:
    """从 provider 包装链解析可读模型名（穿透 .base / .adapter 多层包装）。"""
    base = provider
    for _ in range(5):
        nxt = getattr(base, "base", None) or getattr(base, "adapter", None)
        if nxt is None or nxt is base:
            break
        base = nxt
    model = ""
    if hasattr(base, "_config"):
        try:
            model = str(base._config()[2])
        except Exception:  # noqa: BLE001
            model = ""
    if not model:
        model = ("离线 Demo" if type(base).__name__ == "DemoModel"
                 else getattr(base, "name", type(base).__name__))
    return model


from functools import lru_cache as _lru_cache


@_lru_cache(maxsize=2048)
def clean_final_text(text: str) -> str:
    """清理最终回复里的 <tool_output> 内嵌块（旧端主窗口逻辑）。"""
    import html as _html
    import re

    def replace_tool_output(match: re.Match) -> str:
        inner = re.sub(r"<[^>]+>", "", match.group(1))
        return _html.unescape(inner).strip()

    cleaned = re.sub(
        r"<tool_output\b[^>]*>(.*?)</tool_output>",
        replace_tool_output,
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    # 清理历史遗留的 DSML 标记（11-24 路由根治前模型在正文里写的工具调用）。
    # 原文用全角 ｜（U+FF5C）作分隔符，形如
    #   <｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="x"> ... </｜｜DSML｜｜ invoke>
    # 整块是模型误把工具调用写进正文，对用户无意义——整体移除，不留半截 XML。
    cleaned = re.sub(
        r"<\s*[｜|]{2}\s*DSML\s*[｜|]{2}\s*calls\s*>.*?<\s*/\s*[｜|]{2}\s*DSML\s*[｜|]{2}\s*calls\s*>",
        "", cleaned, flags=re.DOTALL,
    )
    # 兜底：孤立的开/闭标签（没有成对 calls 包裹时）
    cleaned = re.sub(r"<\s*/?\s*[｜|]{2}\s*DSML\s*[｜|]{2}\s*\w+[^>]*>", "", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()
