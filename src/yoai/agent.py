"""YoAi Agent 门面 — 组装 Core + Personal Context + Goal Manager。

计划定位：YoAi Personal Agent 是终端产品，YAI Agent Core 是底层内核。
本模块是二者的接缝：它持有个人状态，把能力交给 Core 内省，并把 Core
的事件流原样透出——YoAi 不重造内核的任何执行/规划/治理逻辑。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yai_core import AgentCore, EventType, ModelResponse, ScriptedModel, discover

_log = logging.getLogger(__name__)

_FIXED_CATALOG_NOTE = (
    "（可用工具及完整参数说明以本次请求附带的工具列表（tools）为准。"
    "未出现在 tools 列表 ≠ 没有该能力：还有大量按需隐藏的扩展工具（如删/移文件用 shell_run，"
    "预览本地 SVG/HTML/图片用 open_url，控制浏览器用 browser_ctl，Office/PDF 用 office_doc）。"
    "觉得当前工具不足以完成操作时，必须先调 find_tools 搜索或直接点名调用已知扩展工具，"
    "确认搜索也找不到后才可如实说明；禁止不查就断言「我没有 XX 工具」并把命令丢给用户手动执行。）"
)


def _bind_fixed_catalog_text(reg: Any) -> None:
    """把当前 registry 实例的 catalog_text 固定为静态指引（仅当前实例，不影响全局）。

    OpenAI 工具模式下完整工具名与描述已由 tools 参数提供；system 首消息不再随预装
    白名单变化，避免跨轮任务 system 字节变化打断前缀缓存。
    """
    if reg is None or getattr(reg, "_yoai_fixed_catalog_bound", False):
        return
    try:
        reg.catalog_text = lambda: _FIXED_CATALOG_NOTE
        reg._yoai_fixed_catalog_bound = True
    except Exception:  # noqa: BLE001
        pass


@dataclass
class _YoAiType:
    """YoAi 自定义事件类型（worker 只读 .value，不改 Core 的 EventType enum）。"""
    value: str


@dataclass
class YoAiEvent:
    """YoAi 侧补充事件（thinking 等 Core 不发但 UI 要展示的过程信息）。"""
    type: Any
    data: dict[str, Any]

from yoai.capabilities import MemoryWriteGate, PersonalCapabilities
from yoai.context import PersonalContext
from yoai.goals import GoalManager


def _default_data_dir() -> Path:
    """数据目录：开发期在项目根/output；打包后固定在 exe 同目录/output。

    打包（PyInstaller onefile）会把 __file__ 指到临时解压目录 _MEIxxxx，
    若沿用 __file__ 推导，每次启动都会换目录、个人状态全部丢失。
    """
    if getattr(sys, "frozen", False):
        # sys.executable = 用户双击的 exe 路径
        return Path(sys.executable).resolve().parent / "output"
    return Path(__file__).resolve().parents[2] / "output"


DEFAULT_DATA_DIR = _default_data_dir()


def _default_model() -> ScriptedModel:
    """未注入模型时的占位模型：明确告知未配置，不伪造答案。"""
    return ScriptedModel([ModelResponse(content="YoAi 已就绪，但尚未配置模型。")])


class YoAiAgent:
    """YoAi 产品门面：一个可被 CLI/未来 Web/桌面壳持有的长期个人智能体。"""

    def __init__(
        self,
        model: Any = None,
        data_dir: str | Path | None = None,
        memory: Any = None,
        outcome_verifier: Any = "auto",
        temporal_memory: bool | Any = True,
        tool_filter: Any = None,
        memory_fallback: bool = False,
        number_supplement: bool = False,
        utterance_index_enabled: bool = True,
        memory_intent_routing: bool = True,
        builtin_tools: bool = False,
        workspace_root: str | Path | None = None,
        readonly_roots: list[str | Path] | None = None,
        project_root: str | Path | None = None,
        project_name: str = "",
        file_change_store: Any = None,   # FileChangeStore：记录项目写操作
        change_context: dict[str, str] | None = None,  # {session_id, project_id}
        channel: Any = None,
        policy: Any = None,
        mcp_manager: Any = None,
        skill_store: Any = None,
        model_timeout: float | None = "env",  # type: ignore[assignment]
        context_compaction: Any = "env",
        extra_tool_specs: Any = None,   # 宿主额外工具：ToolSpec 列表，或返回列表的 callable
        knowledge: Any = None,          # KnowledgeStore；None=按 data_dir 自动创建（YOAI_KNOWLEDGE=0 关闭）
        knowledge_scope: str = "",      # global 或项目 id；空=取 change_context.project_id
        knowledge_context: bool = True, # 是否在 astream 自动注入相关记忆/知识
        max_iters: int | None = None,   # 单轮工具循环上限；None=读 YOAI_MAX_ITERS，未设则用 Core 默认(6)
        budget: Any = None,             # yai_core.kernel.budget.Budget：任务级硬预算
        tool_timeout: float | None = None,  # 单工具超时（秒）；None 不限制
        search_data_dir: str | Path | None = None,  # 搜索配置 search_config.json 所在根数据目录
    ) -> None:
        """组装个人上下文、Core 内核、工具注册与插件热加载。

        tool_filter: 可选 callable(task)->set[str]|None，在每次 astream 开始时按任务
        过滤可用工具（专家白名单接线）。None 或返回 None 表示不限制。默认不启用，
        生产行为完全不变。就地修改 registry 对象以保持 loop 持有的引用一致。
        memory_fallback: 阶段B——模型本轮一个记忆都没写时，是否用确定性规则兜底。
        默认 False（保守，不改既有行为）；验证后再决定是否设默认。
        number_supplement: 阶段C——无条件叠加"数字+名词"事实抽取。默认 False：
        全量A/B已证不显著（63.0%→63.2%, p=1.0），仅数字密集场景按需开启。
        utterance_index_enabled: 原话情景索引层开关，默认 True——每轮收尾将门控允许的原话
        以本地确定性分片写入 `<stem>.utterances.json` sidecar（0 模型 token），供
        `memory_query` 原话层检索补全摘要漏写的细节；只读评测/回放环境可显式传 False。
        memory_intent_routing: 默认 True——YoAi 工具优先路由：只要有工具就走 REACT
        注入完整 schema，让模型自己决定调不调。根治 DIRECT"不给 schema 却给工具目录"
        导致模型吐 DSML 被拒的静默失败（2026-11-24）。不再靠关键词表打地鼠。
        继承 Core 公开 Router 类，不改内核、升级兼容；传 False 恢复纯 Core 行为。
        builtin_tools: 默认 False——是否注册实操工具（file_list/read/create/patch、
        web_search/web_fetch）。开启后 AI 能读写 项目内 workspace/ 目录 内的文件、
        访问公开网页；写操作限白名单子目录并带 Core 的 filesystem_gate。
        保守默认关闭，验证通过后再决定是否设默认。
        workspace_root: builtin_tools 的文件根目录，缺省 项目内 workspace/ 目录。"""
        data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        self._data_dir = data_dir
        # 联网工具的 search_config.json 必须在宿主根数据目录，不能跟着会话记忆目录
        # （聊天模式 data_dir=<root>/sessions/shared、项目模式=<root>/projects/<pid>/memory）
        # 走，否则在设置页配好的 Tavily/Querit key 在会话里全部读不到、退回 keyless。
        _env_data_dir = os.environ.get("YOAI_DATA_DIR", "").strip()
        if search_data_dir is not None:
            self._search_data_dir = Path(search_data_dir)
        elif _env_data_dir:
            self._search_data_dir = Path(_env_data_dir)
        else:
            self._search_data_dir = data_dir
        self.context = PersonalContext(data_dir / "context.json")
        self.goals = GoalManager(data_dir / "goals.json")
        from yoai.task_board import TaskBoardStore
        self.task_board = TaskBoardStore(data_dir / "task_boards.json")
        self._init_temporal_memory(temporal_memory, data_dir)
        self.memory_fallback = bool(memory_fallback)
        self.number_supplement = bool(number_supplement)
        self.utterance_index_enabled = bool(utterance_index_enabled)
        # 长期记忆写入门控（2026-12-09）：按用户本轮原话决定 remember_fact / remember_event
        # 能不能跨会话落盘；临时安排、否定、转述、旧轮授权都不自动放行（见 capabilities.py）。
        self.memory_gate = MemoryWriteGate()
        self.capabilities = PersonalCapabilities(
            self.context, self.goals, self.temporal_memory
        )
        model = _default_model() if model is None else model
        self.model = model   # 宿主可读（如证据采集取真实 usage）
        verifier = self._resolve_verifier(outcome_verifier)
        resolved = self._resolve_model_timeout(model_timeout)
        focus_budget = self._resolve_focus_budget()
        compaction_value = self._configure_context(model, context_compaction, focus_budget)
        # 子代理完成事件暂存：poll 时 drain 进流式队列（前端可见 + 证据采集归属）。
        self._subagent_events: list[YoAiEvent] = []
        self._subagent_turn_count = 0   # 本轮派发计数（astream 起始清零）
        self._configure_core(
            model=model, verifier=verifier, resolved_timeout=resolved, focus_budget=focus_budget,
            compaction_value=compaction_value, memory=memory, channel=channel, policy=policy,
            memory_intent_routing=memory_intent_routing, max_iters=max_iters, budget=budget,
            tool_timeout=tool_timeout,
        )
        # Core 内省公开方法 → ToolSpec，注册进统一 ToolRegistry。
        self.file_change_store = file_change_store
        self.change_context = dict(change_context or {})
        self._init_managers(data_dir, mcp_manager, skill_store, extra_tool_specs)
        self._init_knowledge(data_dir, knowledge, knowledge_scope, knowledge_context)
        self._all_tool_specs = self._build_all_specs(
            builtin_tools, workspace_root, readonly_roots, project_root, project_name)
        self.core.register_tools(self._all_tool_specs)
        from yoai.tools_builtin import DEFAULT_WORKSPACE as _DEF_WS
        self._builtin_tool_root: Path = Path(workspace_root).resolve() if workspace_root else _DEF_WS.resolve()
        self.host_write_enabled: bool = False
        # 插件热加载（2026-11-24）：data_dir/plugins/*.py 每轮 astream 前扫描，
        # 新增/变更的插件工具 diff 注册——旧会话不重启也能用上新工具。
        # 无 plugins 目录时零开销（不扫描）。
        self._plugin_dir: Path | None = (
            Path(data_dir) / "plugins" if data_dir is not None else None
        )
        self._plugin_mtimes: dict[str, float | None] = {}   # stem → 上次加载的 mtime
        self._plugin_tool_names: dict[str, str] = {}        # 工具名 → 来源插件 stem
        self.tool_filter = tool_filter
        self._active_whitelist: set[str] | None = None
        self._skill_whitelist: set[str] | None = None
        self._dynamic_tools: set[str] = set()   # 渐进披露时按需装载的工具
        self._current_task_text: str = ""       # 当前轮用户任务（供工具装载后重算预装载）
        self._turn_auto_tools: set[str] = set() # 当前轮按任务关键词预装载的隐藏工具

    def _init_temporal_memory(self, temporal_memory: bool | Any, data_dir: Path) -> None:
        """时间记忆层（YoAi 内覆盖层）：默认启用，传 False 可关闭以兼容旧行为。"""
        if temporal_memory is False:
            self.temporal_memory = None
        elif temporal_memory is True:
            from yoai.temporal_memory import TemporalMemory
            self.temporal_memory = TemporalMemory(data_dir / "temporal_memory.json")
        else:
            self.temporal_memory = temporal_memory   # 允许注入自定义实例

    def _resolve_verifier(self, outcome_verifier: Any) -> Any:
        """验收器：auto=用 YoAi 真实 verifier（收据 + 查个人事实状态）；
        None=关闭（Core 默认不验收）；也可注入自定义 verifier。"""
        from yoai.verification import build_default_verifier, make_context_assertion
        if outcome_verifier == "auto":
            return build_default_verifier(
                make_context_assertion(self.context), memory_gate=self.memory_gate)
        return outcome_verifier

    @staticmethod
    def _resolve_model_timeout(model_timeout: Any) -> float | None:
        """单次模型调用总时长上限：默认**不设**（None）。

        历史：Core 默认 60s 会误杀 spark-x2.6（带 26+ 工具 schema 首 token 实测
        40s+），曾升到 180s；但长推理/大文件任务仍会被"总时长"硬截断，
        而这类调用本身一直在正常出 token——硬上限解决不了卡住，只会误杀慢活。
        现在交给传输层：socket 读超时负责"卡住"（连续 60s 无增量即失败），
        SuanliAdapter 的 transport_retries 负责"重连"；两者都不是总时长上限。
        如需强制上限，显式设 YOAI_MODEL_TIMEOUT=<秒数>；0/负数/非法值均视为不设。
        """
        if model_timeout != "env":
            return model_timeout
        raw = os.environ.get("YOAI_MODEL_TIMEOUT", "0").strip()
        try:
            value = float(raw)
            return value if value > 0 else None
        except ValueError:
            return None      # 环境变量填错不致命，按默认不设上限处理

    @staticmethod
    def _resolve_focus_budget() -> int:
        """工具 schema 聚焦预算：Core 默认 24，超出后会让模型先做一次"只输出工具名
        JSON 数组"的聚焦调用。推理模型（spark-x2.6）会把这个子任务误当成主任务，
        之后在正文里输出工具名数组而不是真正发 tool_calls（2026-11-25 实测：
        项目模式 30 工具触发聚焦 → 写文件全失败 + [object Object] 乱码）。
        调大预算让全部 schema 一次注入，跳过聚焦；内核零改动、公开构造参数。
        2026-12-16：新增电脑操作 8 + Blender 4 个工具后全量工具数 67，默认 64 会触发聚焦
        （实测子代理的脚本化模型轮次被聚焦调用吃掉），预算随工具增长调到 80。
        2026-12-21：桌面默认再加入定时任务 7 + 业务任务 7，共 91 > 80，重新触发聚焦，
        实测模型聚焦轮漏选 web_search 后误报没有联网搜索；默认再调到 160。
        """
        try:
            return int(os.environ.get("YOAI_SCHEMA_BUDGET", "160").strip())
        except ValueError:
            return 160

    def _configure_context(self, model: Any, context_compaction: Any, focus_budget: int) -> Any:
        """解析上下文窗口/压缩预算并返回传给 Core 的 compaction 配置。"""
        # 上下文摘要压缩（2026-12-12）：Core 的 CompactionPolicy 把旧轮压成一条摘要、
        # 最近完整轮原样保留，失败回退硬裁剪——此前 YoAi 从不开启，长会话到
        # Context 硬上限就静默丢弃最旧轮，模型会「忘掉」早期目标。
        # 默认开启（对齐第一梯队的 auto-compact），环境变量可调/关：
        #   YOAI_CONTEXT_COMPACT=0      关闭
        #   YOAI_CONTEXT_MAX_CHARS=<n>  会话工作区字符预算
        # 默认预算 120000 字符（2026-12-13 起）：Core 新增 context_max_chars
        # 配置链后，预算不再被 24000 写死上限卡住——字符只是 token 的代理量，
        # 120000 约合中文 8-12 万 token、英文 3 万 token，落在主流 128K+ 窗口
        # 模型内；小窗口模型/网关请用该环境变量调回。压缩水位与 Context 预算
        # 同源（hard 0.85 / target 0.5），子代理继承同一预算（见 subagent.py）。
        from yai_core.kernel.compaction import CompactionPolicy
        _default_ctx_chars = 120000
        try:
            _ctx_budget = int(os.environ.get(
                "YOAI_CONTEXT_MAX_CHARS", str(_default_ctx_chars)).strip())
            if _ctx_budget <= 0:
                _ctx_budget = _default_ctx_chars
        except ValueError:
            _ctx_budget = _default_ctx_chars
        self._context_max_chars = _ctx_budget
        # token 预算（2026-12-13，经 Core PR 新增 context_max_tokens 配置链）：
        # 字符口径对中英混排误差大（120000 字符 ≈ 英文 3 万 token / 中文 10 万），
        # token 口径启用时压缩触发与硬裁剪都按 estimate_tokens 估算计量。
        # 按当前模型窗口对齐（2026-12-16）：128K→102000 token，200K→160000；
        # YOAI_CONTEXT_MAX_TOKENS 显式设置时优先（=0 关闭回字符口径），
        # 默认预算来自 model_context.budget_for_model（窗口 × 0.8），
        # 子代理继承同一预算（见 subagent.py）。
        from yoai.model_context import budget_for_model, provider_model_name
        _model_ctx = budget_for_model(provider_model_name(model))
        self._context_window_tokens = int(_model_ctx["window_tokens"])
        self._context_window_source = str(_model_ctx["source"])
        self._context_model_name = str(_model_ctx["model"])
        _keep_recent = int(_model_ctx["keep_recent_rounds"])
        _raw_tok = os.environ.get("YOAI_CONTEXT_MAX_TOKENS", "").strip()
        if _raw_tok:
            try:
                _tok_budget = int(_raw_tok)
            except ValueError:
                _tok_budget = int(_model_ctx["budget_tokens"])
        else:
            _tok_budget = int(_model_ctx["budget_tokens"])
        self._context_max_tokens = _tok_budget if _tok_budget > 0 else 0
        self._context_budget_source = (
            "off" if self._context_max_tokens == 0
            else ("env" if _raw_tok else str(_model_ctx["source"]))
        )

        def _make_policy(_chars: int):
            _p = CompactionPolicy.from_context_window(
                _chars, keep_recent_rounds=_keep_recent, hard_ratio=0.85, target_ratio=0.5)
            if self._context_max_tokens > 0:
                # 旧 Core 无 max_tokens 字段时跳过（签名守卫同 context_max_* 口径）
                from dataclasses import fields as _dc_fields, replace as _dc_replace
                if "max_tokens" in {f.name for f in _dc_fields(_p)}:
                    _p = _dc_replace(_p, max_tokens=int(self._context_max_tokens * 0.85))
            return _p

        self._full_schema_budget = focus_budget   # 子代理继承（见 subagent.py）
        if context_compaction == "env":
            _compact_raw = os.environ.get("YOAI_CONTEXT_COMPACT", "1").strip().lower()
            if _compact_raw in ("0", "off", "false", "no"):
                compaction_value: Any = False
            else:
                try:
                    compaction_value = _make_policy(_ctx_budget)
                except ValueError:   # 环境变量填了过小的值：按默认策略，不让构造崩掉
                    compaction_value = _make_policy(_default_ctx_chars)
                    self._context_max_chars = _default_ctx_chars
        elif context_compaction is True:
            compaction_value = _make_policy(_ctx_budget)
        else:   # False 或调用方给的 CompactionPolicy 实例，原样透传
            compaction_value = context_compaction
        # 增量压缩前置（2026-12-12）：运行前先把旧轮摘要写回记忆覆盖层，
        # 避免 Core 循环内压缩只改单轮 ctx、每轮重复摘要。前提是 memory 带
        # plan/commit_compaction（ConversationMemory）；普通 store 由循环兜底。
        self._compaction_policy = compaction_value
        return compaction_value

    def _configure_core(
        self, *, model: Any, verifier: Any, resolved_timeout: float | None, focus_budget: int,
        compaction_value: Any, memory: Any, channel: Any, policy: Any, memory_intent_routing: bool,
        max_iters: int | None, budget: Any, tool_timeout: float | None,
    ) -> None:
        """组装 Core 构造参数并创建 AgentCore 实例。"""
        # 审批通道与权限策略在构造时绑定（Core 的 loop 持有引用，事后换无效）。
        # 同时留一份引用给子代理（subagent.py）：子代理继承同一策略与审批通道。
        self._channel = channel
        self._policy = policy
        from yoai.tool_catalog import YoAiToolCatalog
        self._tool_catalog = YoAiToolCatalog(self)
        core_kwargs: dict[str, Any] = {
            "outcome_verifier": verifier,
            "discovery": self._tool_catalog,   # 真实目录：request_capability 与路由缺口发现共用
            "model_timeout": resolved_timeout,
            "full_schema_budget": focus_budget,
            "context_compaction": compaction_value,
        }
        # 上下文预算透传（Core 新配置链）：旧 Core 无此参数时跳过（兼容），
        # 预算仍记在 self._context_max_chars 上供子代理/诊断读取。
        # 若装错旧 Core（如系统 site-packages 里的旧版）导致关键参数缺失，必须显式告警，不再静默吞掉。
        self._core_capability_warnings: list[str] = []
        try:
            import inspect as _inspect
            import yai_core as _yc_mod
            _core_params = _inspect.signature(AgentCore.__init__).parameters
            if self._context_max_tokens > 0 and "context_max_tokens" not in _core_params:
                warn = (
                    f"当前加载的 yai_core 不支持 context_max_tokens（期望配置 {self._context_max_tokens}）；"
                    f"实际加载路径：{getattr(_yc_mod, '__file__', '?')}。请检查 PYTHONPATH 或锁版安装。"
                )
                self._core_capability_warnings.append(warn)
                _log.warning("core capability mismatch: %s", warn)
            elif "context_max_chars" in _core_params:
                core_kwargs["context_max_chars"] = self._context_max_chars
            if "context_max_tokens" in _core_params:
                core_kwargs["context_max_tokens"] = self._context_max_tokens
            # Core 预算计入工具 schema 固定开销 + 瞬态块放尾部保护前缀缓存（显式 opt-in，签名守卫兼容旧 Core）
            for _opt_key in ("count_tools_in_budget", "transient_at_tail"):
                if _opt_key in _core_params and os.environ.get("YOAI_CORE_ECONOMIC_CTX", "1").strip().lower() not in ("0", "off", "false", "no"):
                    core_kwargs[_opt_key] = True
            # 多步工具任务（建模/桌面操作）6 轮不够用：可显式传或 YOAI_MAX_ITERS 调大；未设保持 Core 默认。
            _iters = max_iters
            if _iters is None:
                _raw_iters = os.environ.get("YOAI_MAX_ITERS", "").strip()
                if _raw_iters:
                    try:
                        _iters = int(_raw_iters)
                    except ValueError:
                        _iters = None
            if _iters is not None and "max_iters" in _core_params:
                core_kwargs["max_iters"] = max(1, min(50, int(_iters)))
            if budget is not None and "budget" in _core_params:
                core_kwargs["budget"] = budget
            if tool_timeout is not None and float(tool_timeout) > 0 and "tool_timeout" in _core_params:
                core_kwargs["tool_timeout"] = float(tool_timeout)
        except (TypeError, ValueError):
            pass
        # 实操工具（文件/联网）：Core 公开 API 注册，内核零改动、升级兼容。
        if memory is not None:
            core_kwargs["memory"] = memory
        if channel is not None:
            core_kwargs["channel"] = channel
        if policy is not None:
            core_kwargs["policy"] = policy
        # YoAi 侧路由：有工具就注入完整 schema（REACT），让模型自己决定调不调。
        # 根治 DIRECT"不给 schema 却给工具目录"的矛盾——不再靠词表打地鼠。
        # 继承 Core 公开类，不改内核、升级兼容；False 关闭恢复纯 Core 行为。
        self._router = None
        if memory_intent_routing:
            from yoai.routing import YoAiRouter
            self._router = YoAiRouter()
            core_kwargs["router"] = self._router
        # Core 主循环模型外包一层失败收口：网关 503/429 等错误不再以
        # "[模型网关错误]..." 普通文本进入 assistant 历史与 DONE(ok)，而是走 Core
        # 标准 model error（ERROR + DONE(status=error)）。self.model 保留底层 provider
        # 供旁路用量/决策读取（2026-12-24）。
        from yoai.models.fail_closed import FailClosedModelProvider
        self._core_model = FailClosedModelProvider(model)
        self.core = AgentCore(self._core_model, **core_kwargs)
        # 聚焦护栏：工具超预算时也钉住 web_search / 网页读取 / 文件读写等基础工具；
        # 避免聚焦轮漏选后被误判为宿主缺少搜索能力。
        try:
            from yoai.tool_resilience import install_focus_guard
            install_focus_guard(self.core)
        except Exception as exc:  # noqa: BLE001 - 护栏失败不影响主体
            _log.debug("focus guard install failed: %s", exc)
        # 透明按需装载（漏预载工具点名直达自动装载，审批/参数校验照旧）+ 错误高密度摘要回传
        try:
            from yoai.lazy_executor import install_lazy_executor
            install_lazy_executor(self)
        except Exception as exc:  # noqa: BLE001 - 增强失败不影响主体
            _log.debug("lazy executor install failed: %s", exc)
        # OS 与命令语言前置环境卡：固定瞬态块注入尾部，不进持久化历史、不破坏前缀缓存
        try:
            from yoai.os_env_prompt import install_os_env_provider
            install_os_env_provider(self)
            from yoai.modeling_prompt import install_modeling_guide_provider
            install_modeling_guide_provider(self)
        except Exception:  # noqa: BLE001
            pass
        # 固定 system 工具目录占位：避免 registry 白名单变化改写首条 system 消息而打断前缀缓存
        _bind_fixed_catalog_text(getattr(self.core, "registry", None))

    def _init_managers(
        self, data_dir: Path, mcp_manager: Any, skill_store: Any, extra_tool_specs: Any,
    ) -> None:
        if mcp_manager is None:
            from yoai.mcp import McpManager
            mcp_manager = McpManager(data_dir)
        self.mcp_manager = mcp_manager
        if skill_store is None:
            from yoai.skills import SkillStore
            skill_store = SkillStore(data_dir)
        self.skill_store = skill_store
        self._extra_tool_specs = extra_tool_specs

    def _init_knowledge(
        self, data_dir: Path, knowledge: Any, knowledge_scope: str, knowledge_context: bool,
    ) -> None:
        self._knowledge_enabled = os.environ.get(
            "YOAI_KNOWLEDGE", "1").strip().lower() not in ("0", "off", "false", "no")
        if knowledge is None and self._knowledge_enabled:
            try:
                from yoai.knowledge import KnowledgeStore
                knowledge = KnowledgeStore(Path(data_dir) / "knowledge")
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] knowledge init failed: {exc}", file=_sys.stderr, flush=True)
                knowledge = None
        self.knowledge = knowledge
        self.knowledge_scope = str(
            knowledge_scope or self.change_context.get("project_id") or "global"
        ).strip() or "global"
        self._knowledge_context = bool(knowledge_context)

    def set_skill_whitelist(self, tools: set[str]) -> None:
        """技能声明 enforce_tools 后叠加白名单；下次 astream 生效。"""
        self._skill_whitelist = set(tools)

    def clear_skill_whitelist(self) -> None:
        self._skill_whitelist = None

    def set_host_write_enabled(self, enabled: bool) -> None:
        """按会话独立开关：允许 file_* 工具直接读写宿主机盘符绝对路径（默认关闭）。

        原地替换当前 agent 实例 Core registry 中的 4 个 file_* 规格（handler/gate 立即生效，
        新描述在下一轮模型请求自动带上），不影响其它会话实例。
        """
        enabled = bool(enabled)
        if getattr(self, "host_write_enabled", False) == enabled:
            return
        from yoai.tools_builtin import builtin_tool_specs
        wanted = {"file_list", "file_read", "file_create", "file_patch"}
        fresh = {s.name: s for s in builtin_tool_specs(self._builtin_tool_root, host_write=enabled)
                 if s.name in wanted}
        reg = self.core.registry
        for name, spec in fresh.items():
            if reg.has(name):
                reg._tools[name] = spec
        self._all_tool_specs = [fresh.get(s.name, s) for s in self._all_tool_specs]
        self.host_write_enabled = enabled

    def _build_all_specs(
        self,
        builtin_tools: bool = False,
        workspace_root: str | Path | None = None,
        readonly_roots: list[str | Path] | None = None,
        project_root: str | Path | None = None,
        project_name: str = "",
    ) -> list[Any]:
        """构造基础工具表（capabilities + 实操 + meta），__init__ 与 refresh 共用。"""
        from yoai.capabilities import LEGACY_MEMORY_TOOL_NAMES
        specs = [
            self._with_memory_gate(s)
            for s in discover(self.capabilities)
            if s.name not in LEGACY_MEMORY_TOOL_NAMES
        ]
        # 实操工具（文件/联网）：Core 公开 API 注册，内核零改动、升级兼容。
        # 默认关闭，验证后再决定是否设默认。
        if builtin_tools:
            from yoai.tools_builtin import builtin_tool_specs, readonly_tool_specs
            specs = specs + builtin_tool_specs(workspace_root,
                                             data_dir=getattr(self, "_search_data_dir", None),
                                             host_write=getattr(self, "host_write_enabled", False))
            # 只读挂载扩展目录（如宿主项目源码，供 AI 调试宿主自己）：
            # 仅 file_ro_inspect，路径必须落在白名单根内，无写类操作。
            if readonly_roots:
                specs = specs + readonly_tool_specs(readonly_roots)
                # 可发现性：模型看到 file_list 就想读宿主机盘符，但那受沙箱限制必失败。
                # 在 Core 工具描述上追加提示（YoAi 侧包装，内核零改动）——
                # 引导它遇到绝对路径/盘符时立刻改用 file_ro_*。
                _hint = (
                    " 【YoAi 提示】本工具受工作区沙箱限制，不能访问宿主机盘符绝对路径"
                    "（如 <盘符>:\\...）。用户要看宿主机项目目录/文件时，改用 file_ro_inspect(action='list'/'read')"
                    "（path 传相对挂载根的路径，或留空列顶层）。"
                )
                for s in specs:
                    if s.name in ("file_list", "file_read", "shell_run"):
                        s.description = (s.description or "") + _hint
        # 文件改动记录回调：项目工具与代码工具（patch_text）共用——把写操作
        # 落进 FileChangeStore（产物/改动 UI 的数据源）。失败不影响主流程。
        def _on_change(action: str, path: str, before: str, after: str) -> None:
            store = getattr(self, "file_change_store", None)
            if store is None:
                return
            try:
                store.append(
                    session_id=self.change_context.get("session_id", ""),
                    project_id=self.change_context.get("project_id", ""),
                    run_id=self.change_context.get("run_id", ""),
                    path=path, action=action, before=before, after=after,
                )
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] file change record failed: {exc}", file=_sys.stderr, flush=True)

        # 项目模式：挂载项目文件夹的读写工具（严格限制在项目根内）。
        # 权限：proj_inspect 进 smart 自动白名单；proj_write/patch 不在白名单
        # → smart/manual 档下走 Core 审批通道；full(allow_all) 档直接放行。
        if project_root is not None:
            from yoai.project_tools import project_tool_specs

            specs = specs + project_tool_specs(project_root, project_name, on_change=_on_change)
        # 代码工具（2026-12-13）：grep/glob/精确 patch/git/测试回路，生效根 =
        # 项目根优先、否则工作区根。与 file/proj 工具并存但分工不同：找代码用
        # grep_search（不要逐个文件读），小改用 patch_text（不要整文件重写）。
        # 根路径同时记在 self 上，供子代理 worktree 隔离重建工具用。
        self._project_root_path = Path(project_root).resolve() if project_root else None
        self._project_name_value = str(project_name or "")
        self._workspace_root_path = Path(workspace_root).resolve() if workspace_root else None
        if builtin_tools or project_root is not None:
            try:
                from yoai.code_tools import code_tool_specs
                from yoai.tools_builtin import DEFAULT_WORKSPACE
                _code_root = project_root or workspace_root or DEFAULT_WORKSPACE
                self._code_root = Path(_code_root).resolve()
                specs = specs + code_tool_specs(_code_root, on_change=_on_change)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] code tools failed: {exc}", file=_sys.stderr, flush=True)
        # 电脑操作底座（2026-12-16）：截屏/窗口/键鼠/批处理，对标 Skydive 的桌面操作。
        # 仅 Windows 有实操，非 Windows 如实返回不可用；YOAI_COMPUTER=0 可关。
        # 感知类进智能/只读白名单；执行类（computer_action/batch/computer_task）不进 → 弹窗确认。
        if builtin_tools and os.environ.get("YOAI_COMPUTER", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.computer_tools import computer_tool_specs
                from yoai.computer_agent import computer_task_specs
                from yoai.tools_builtin import DEFAULT_WORKSPACE
                _pc_root = project_root or workspace_root or DEFAULT_WORKSPACE
                specs = specs + computer_tool_specs(_pc_root) + computer_task_specs(_pc_root)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] computer tools failed: {exc}", file=_sys.stderr, flush=True)
        # Office/PDF 深度处理（office_doc）与浏览器自动化（browser_ctl）：单工具多动作，
        # 按需路由装载，避免撑大普通聊天首轮 schema。YOAI_OFFICE=0 / YOAI_BROWSER=0 可关。
        if builtin_tools and os.environ.get("YOAI_OFFICE", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.tools_office import office_tool_specs
                from yoai.tools_builtin import DEFAULT_WORKSPACE
                _of_root = project_root or workspace_root or DEFAULT_WORKSPACE
                _of_data = getattr(self, "_search_data_dir", None) or getattr(self, "_data_dir", None)
                specs = specs + office_tool_specs(_of_root, data_dir=_of_data, project_root=project_root)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] office tools failed: {exc}", file=_sys.stderr, flush=True)
        if builtin_tools and os.environ.get("YOAI_BROWSER", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.tools_browser import browser_tool_specs
                from yoai.tools_builtin import DEFAULT_WORKSPACE
                _br_root = project_root or workspace_root or DEFAULT_WORKSPACE
                _br_data = getattr(self, "_search_data_dir", None) or getattr(self, "_data_dir", None)
                specs = specs + browser_tool_specs(_br_root, data_dir=_br_data, project_root=project_root)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] browser tools failed: {exc}", file=_sys.stderr, flush=True)
        # Blender 建模工具链（2026-12-16）：bpy 后台执行 + 场景检查 + 渲染回看。
        # YOAI_BLENDER=0 可关；没装 Blender 时 blender_info 如实报不可用。
        if builtin_tools and os.environ.get("YOAI_BLENDER", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.blender_tools import blender_tool_specs
                from yoai.tools_builtin import DEFAULT_WORKSPACE
                _bl_root = project_root or workspace_root or DEFAULT_WORKSPACE
                specs = specs + blender_tool_specs(_bl_root)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] blender tools failed: {exc}", file=_sys.stderr, flush=True)
        # 本地渲染预览与视觉回看（HTML/SVG 无头截图 + 图片视觉检查）：默认开启，YOAI_PREVIEW_FILE=0 可关。
        if builtin_tools and os.environ.get("YOAI_PREVIEW_FILE", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.tools_preview import preview_tool_specs
                from yoai.tools_builtin import DEFAULT_WORKSPACE
                _pv_root = project_root or workspace_root or DEFAULT_WORKSPACE
                specs = specs + preview_tool_specs(_pv_root)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] preview tools failed: {exc}", file=_sys.stderr, flush=True)
        # 结构化参数化 3D 建模（model_compose_blender / model_compose_web3d）：工具层保证几何法线/防扭转/
        # 材质灯光/自动取景，并内置生成后渲染截图 + 自动视觉分析返回，替代手写裸 bpy/Three.js + 堆手册。
        # 按需由 tool_router 预载，不撑闲聊首轮。YOAI_COMPOSE=0 可关。
        if builtin_tools and os.environ.get("YOAI_COMPOSE", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.model_compose_web3d import compose_tool_specs
                from yoai.tools_builtin import DEFAULT_WORKSPACE
                _cm_root = project_root or workspace_root or DEFAULT_WORKSPACE
                specs = specs + compose_tool_specs(_cm_root)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] compose tools failed: {exc}", file=_sys.stderr, flush=True)
        # 私人工作台原生适配（workbench_query / workbench_action）：直读直写本地数据服务，
        # 与原生 React 面板共用同一数据源与锁；按需路由预载与工具目录检索发现，不占闲聊首轮。
        # YOAI_WORKBENCH_TOOLS=0 可关闭。
        if builtin_tools and os.environ.get("YOAI_WORKBENCH_TOOLS", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.tools_workbench import workbench_tool_specs
                from yoai.tools_builtin import DEFAULT_WORKSPACE
                _wb_root = project_root or workspace_root or DEFAULT_WORKSPACE
                _wb_data = getattr(self, "_search_data_dir", None) or getattr(self, "_data_dir", None)
                specs = specs + workbench_tool_specs(_wb_root, data_dir=_wb_data, project_root=project_root)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] workbench tools failed: {exc}", file=_sys.stderr, flush=True)
        # 原生无限画布（canvas_query / canvas_action）：与画布界面共享同一存储与任务引擎，
        # 支持生图/Blender建模/视频生成/序列拼接等卡片派生操作。YOAI_CANVAS_TOOLS=0 可关闭。
        if builtin_tools and os.environ.get("YOAI_CANVAS_TOOLS", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.tools_canvas import canvas_tool_specs
                _cv_root = project_root or workspace_root or DEFAULT_WORKSPACE
                _cv_data = getattr(self, "_search_data_dir", None) or getattr(self, "_data_dir", None)
                specs = specs + canvas_tool_specs(_cv_root, data_dir=_cv_data, project_root=project_root)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] canvas tools failed: {exc}", file=_sys.stderr, flush=True)
        # 通用外部服务连接器（connector_query / connector_action，GitHub 样板）：Token 本地加密，读写分权审批，
        # 按需路由预载不占闲聊首轮。YOAI_CONNECTOR_TOOLS=0 可关闭。
        if builtin_tools and os.environ.get("YOAI_CONNECTOR_TOOLS", "1").strip().lower() not in ("0", "off", "false", "no"):
            try:
                from yoai.tools_connectors import connector_tool_specs
                _ct_data = getattr(self, "_search_data_dir", None) or getattr(self, "_data_dir", None)
                specs = specs + connector_tool_specs(_ct_data)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] connector tools failed: {exc}", file=_sys.stderr, flush=True)
        # MCP：标准协议外部 server 暴露的工具，经 Core ToolSpec(source=mcp) 同构注册。
        # 配置无 server 时零开销；坏 server 不影响其它工具。
        self._external_tool_names: set[str] = set()
        manager = getattr(self, "mcp_manager", None)
        if manager is not None:
            try:
                mcp_specs = list(manager.tool_specs() or [])
                specs = specs + mcp_specs
                self._external_tool_names.update(
                    str(getattr(s, "name", "") or "") for s in mcp_specs
                )
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] mcp discovery failed: {exc}", file=_sys.stderr, flush=True)
        # Skills：配置化技能包，提供 skill_list / skill_load 元工具。
        skill_store = getattr(self, "skill_store", None)
        if skill_store is not None:
            try:
                specs = specs + skill_store.tool_specs(self)
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] skill discovery failed: {exc}", file=_sys.stderr, flush=True)
        # 宿主额外工具（如定时任务 schedule_*）：callable 在构造时求值；坏了不影响其它工具。
        extra = getattr(self, "_extra_tool_specs", None)
        if extra is not None:
            try:
                items = extra() if callable(extra) else extra
                extra_list = list(items or [])
                specs = specs + extra_list
                self._external_tool_names.update(
                    str(getattr(s, "name", "") or "") for s in extra_list
                )
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] extra tools failed: {exc}", file=_sys.stderr, flush=True)
        # 项目记忆 / 个人知识库工具（kb_query / kb_write / kb_delete）。
        knowledge = getattr(self, "knowledge", None)
        if knowledge is not None:
            try:
                specs = specs + knowledge.tool_specs(getattr(self, "knowledge_scope", "global"))
            except Exception as exc:  # noqa: BLE001
                import sys as _sys
                print(f"[yoai] knowledge tools failed: {exc}", file=_sys.stderr, flush=True)
        # 子代理工具：委派独立子任务（handler 惰性取宿主，构造次序无关）。
        # YOAI_SUBAGENT=0 可关；坏导入不影响其余工具表。
        try:
            from yoai.subagent import (
                build_spawn_agent_spec, build_spawn_agents_spec, subagent_enabled)
            if subagent_enabled():
                specs.append(build_spawn_agent_spec(lambda: self))
                specs.append(build_spawn_agents_spec(lambda: self))
        except Exception as exc:  # noqa: BLE001
            import sys as _sys
            print(f"[yoai] subagent spec failed: {exc}", file=_sys.stderr, flush=True)
        # 任务工作台（2026-12-21）：当前会话的轻量计划/进度，跨上下文压缩保留。
        try:
            from yoai.task_board import task_board_enabled, task_board_tool_specs
            if task_board_enabled():
                specs = specs + task_board_tool_specs(lambda: self)
        except Exception as exc:  # noqa: BLE001
            import sys as _sys
            print(f"[yoai] task board spec failed: {exc}", file=_sys.stderr, flush=True)
        # 工具搜索/按需装载（2026-12-21）：小模型在几十个 schema 里容易迷失；
        # 默认关闭，YOAI_TOOL_DISCLOSURE=1 时只常驻核心工具，其余按需 load。
        try:
            from yoai.tool_resilience import tool_discovery_specs
            specs = specs + tool_discovery_specs(lambda: self)
        except Exception as exc:  # noqa: BLE001
            import sys as _sys
            print(f"[yoai] tool discovery spec failed: {exc}", file=_sys.stderr, flush=True)
        # list_tools：模型自省能力边界（列全部工具名+描述），不再靠猜；
        # request_capability 由 Core 的 discovery 机制注册为 meta_tool 并拦截处理。
        specs.append(self._build_list_tools_spec())
        _revert_spec = self._build_revert_file_change_spec()
        if _revert_spec is not None:
            specs.append(_revert_spec)
        # 超长工具结果句柄回读（阶段 2.3.3，只读、按 session_id 校验归属）
        try:
            from yoai.tool_output_store import tool_result_slim_v2_enabled
            if tool_result_slim_v2_enabled():
                from yoai.tool_output_store import build_read_tool_output_spec
                specs.append(build_read_tool_output_spec(lambda: self))
        except Exception as exc:  # noqa: BLE001
            import sys as _sys
            print(f"[yoai] tool output handle spec failed: {exc}", file=_sys.stderr, flush=True)
        # 记录当前环境的专用外部写入工具名，供长期记忆写入门控被拒时给出专用存储自救指引
        try:
            if getattr(self, "memory_gate", None) is not None:
                from yoai.capabilities import external_write_tool_names
                self.memory_gate.external_write_tools = external_write_tool_names(
                    getattr(self, "_external_tool_names", ()) or ()
                )
        except Exception as exc:  # noqa: BLE001
            _log.debug("external write tools classify skipped: %s", exc)
        # 工具调用韧性（2026-12-21）：只读临时错误有限重试 + 失败修复提示。
        try:
            from yoai.tool_resilience import wrap_specs_resilient
            specs = wrap_specs_resilient(specs)
        except Exception as exc:  # noqa: BLE001
            import sys as _sys
            print(f"[yoai] tool resilience wrap failed: {exc}", file=_sys.stderr, flush=True)
        # 相近工具区分提示（2026-12-21）：只在 YoAi 侧改写描述，不动 Core。
        try:
            from yoai.tool_resilience import apply_disambiguation_hints
            specs = apply_disambiguation_hints(
                specs, external_names=getattr(self, "_external_tool_names", None),
            )
        except Exception as exc:  # noqa: BLE001
            import sys as _sys
            print(f"[yoai] tool hints failed: {exc}", file=_sys.stderr, flush=True)
        return specs

    def _with_memory_gate(self, spec: Any) -> Any:
        """给长期记忆写入工具挂门控（Core 的 ToolGovernance.gate，handler 之前判定）。

        被拦下的调用不进 handler：收据 not_started、没有副作用，模型收到真实的拒绝原因。
        已有 gate 时先跑原 gate，原 gate 拒绝就以它为准。
        """
        gate_owner = getattr(self, "memory_gate", None)
        if gate_owner is None or getattr(spec, "name", "") not in ("remember_fact", "remember_event"):
            return spec
        from dataclasses import replace as _replace

        memory_gate = gate_owner.gate_for(spec.name)
        previous = getattr(spec.governance, "gate", None)
        if previous is None:
            combined = memory_gate
        else:
            def combined(arguments, subject, _prev=previous, _mine=memory_gate):
                decision = _prev(arguments, subject)
                if decision is not None and getattr(decision, "reject", ""):
                    return decision
                return _mine(arguments, subject)
        return _replace(spec, governance=_replace(spec.governance, gate=combined))

    def _build_revert_file_change_spec(self) -> Any:
        """撤销文件改动（代码级 checkpoint 的轻量版）：按 FileChangeStore 的记录
        把文件恢复到改之前；新建文件则删除。文件在之后被改过（当前内容与记录
        的 after 不一致）就拒绝执行，防撤销覆盖更新的改动。无存储时不注册。"""
        store = getattr(self, "file_change_store", None)
        root = getattr(self, "_code_root", None)
        if store is None or root is None:
            return None
        import json as _json

        from yai_core import build_spec

        def revert_file_change(path: str, change_id: str = "") -> str:
            """撤销对某个文件的最近一次修改，恢复到修改前的内容（新建文件会被删除）。
            path 传相对路径；change_id 可选（改动记录 id，不填则按该路径最近一条）。
            文件在那次修改之后被改过时拒绝执行——先重新读取确认，不要硬撤销。"""
            from pathlib import Path as _Path
            root_p = _Path(root).resolve()
            raw = _Path(str(path or ""))
            target = (root_p / raw) if not raw.is_absolute() else raw
            try:
                target.resolve().relative_to(root_p)
            except (ValueError, RuntimeError):
                return _json.dumps({"error": f"path 不在生效根内：{path}"}, ensure_ascii=False)
            target = target.resolve()
            ctx = getattr(self, "change_context", {}) or {}
            session_id = str(ctx.get("session_id", ""))
            records = store.load(session_id=session_id) if session_id else store.load()
            cand = None
            for rec in records:   # load 返回 newest-first
                if change_id and rec.get("id") != str(change_id):
                    continue
                rec_path = str(rec.get("path", ""))
                try:
                    rec_abs = (root_p / rec_path).resolve()
                except (OSError, ValueError, RuntimeError) as exc:
                    _log.debug("revert_file_change skipped invalid path %r: %s", rec_path, exc)
                    continue
                if rec_path == str(path) or rec_abs == target:
                    cand = rec
                    break
            if cand is None:
                return _json.dumps({"error": "未找到该文件的改动记录（不在本会话的记录里）。"}, ensure_ascii=False)
            result = store.apply_revert(cand, root_p, run_id=str(ctx.get("run_id", "")))
            if not result.get("ok"):
                return _json.dumps({"error": result.get("error", "撤销失败")}, ensure_ascii=False)
            return _json.dumps({"reverted": True, "path": str(path),
                                  "from_change_id": cand.get("id"),
                                  "from_action": cand.get("action")}, ensure_ascii=False)

        return build_spec(revert_file_change)

    def _build_list_tools_spec(self) -> Any:
        """构造 list_tools 工具：运行时读 Core registry（真实全量工具表）。"""
        import json

        from yai_core import build_spec

        def list_tools() -> str:
            """列出当前会话可用工具（名称+简介，标注是否已装载）。已知未装载工具名也可直接调用（会自动装载执行）。"""
            from yoai.tool_resilience import tool_disclosure_enabled
            from yoai.tool_router import tool_route_v2_enabled
            disclosure = (
                (tool_disclosure_enabled() or tool_route_v2_enabled())
                and getattr(self, "tool_filter", None) is None
                and not getattr(self, "_skill_whitelist", None)
            )
            if disclosure:
                specs = list(getattr(self, "_all_tool_specs", None) or [])
                known = {s.name for s in specs}
                # Core 注入的 meta 工具（如 request_capability）不在 _all_tool_specs 里
                if self.core is not None:
                    specs += [s for s in self.core.registry.all() if s.name not in known]
            else:
                specs = self.core.registry.all() if self.core is not None else self._all_tool_specs
            visible = (
                {s.name for s in self.core.registry.all()}
                if disclosure and self.core is not None else None
            )
            items = []
            for s in specs:
                first_line = " ".join((s.description or "").split()).split("\n")[0][:56]
                item = {"name": s.name, "description": first_line}
                if visible is not None:
                    item["loaded"] = s.name in visible
                    item["requires_load"] = s.name not in visible
                items.append(item)
            return json.dumps(items, ensure_ascii=False, separators=(",", ":"))

        return build_spec(list_tools)

    def _apply_tool_filter(self, task: str) -> None:
        """按 tool_filter 结果就地重建工具表；保持 core 与 loop 共享的 registry 引用不变。

        就地改 _tools 而不是替换 registry 对象——loop 在构造时已绑定旧引用（见 agent.py
        memory 同理）。这是 YoAi 内对 Core 对象的操作，不修改 Core 源码。
        """
        base = self.tool_filter(task) if self.tool_filter is not None else None
        skill = getattr(self, "_skill_whitelist", None)
        v2_on = False
        # 只有「没有显式 tool_filter / skill 白名单」时才套工具路由/渐进披露；
        # 显式 filter 返回 None 仍按旧契约表示不限制（全量工具）。
        _is_scripted_model = False
        try:
            from yai_core import ScriptedModel as _CoreScripted
            from yoai.demo_model import DemoModel as _DemoModel
            _m_obj = getattr(self, "model", None)
            # 精确类型判断：仅标准 Script/Demo 模型本身豁免；自定义 achat 子类（如回放测量模型）仍走路由
            _is_scripted_model = type(_m_obj) in (_CoreScripted, _DemoModel)
        except Exception:
            _is_scripted_model = False
        if self.tool_filter is None and skill is None and not _is_scripted_model:
            try:
                from yoai.tool_router import route_tool_names, tool_route_v2_enabled
                v2_on = tool_route_v2_enabled()
                if v2_on:
                    v2_tools = set(route_tool_names(self, task))
                    self._turn_auto_tools = v2_tools
                    base = v2_tools | set(getattr(self, "_dynamic_tools", set()) or ())
            except Exception as exc:  # noqa: BLE001 - 路由层异常退回旧逻辑
                _log.warning("tool route v2 failed, fallback to legacy: %s", exc)
                v2_on = False
        if not v2_on and base is None and self.tool_filter is None and skill is None:
            try:
                from yoai.tool_resilience import (
                    CORE_ALWAYS,
                    auto_preload_names,
                    tool_disclosure_enabled,
                )
                if tool_disclosure_enabled():
                    auto_tools = set(auto_preload_names(self, task))
                    self._turn_auto_tools = auto_tools
                    base = (set(CORE_ALWAYS) | set(getattr(self, "_dynamic_tools", set()))
                            | auto_tools)
            except Exception as exc:  # noqa: BLE001 - 披露层坏了退回全量工具
                _log.warning("tool disclosure failed, fallback to all tools: %s", exc)
        if base is None and skill is None:
            return
        if base is None:
            whitelist: set[str] | None = set(skill) if skill else None
        elif skill is None:
            whitelist = set(base)
        else:
            whitelist = set(base) & set(skill)
        if whitelist == self._active_whitelist:
            return   # 无变化，避免每次重建
        reg = self.core.registry
        if whitelist is None:
            target = self._all_tool_specs
        else:
            allowed = set(whitelist)
            target = []
            dynamic_names = set(getattr(self, "_dynamic_tools", set()) or ())
            policy = getattr(self, "_policy", None)
            strict_allowed = (
                set(getattr(policy, "allowed") or set())
                if getattr(policy, "_yoai_strict_allowlist", False) and hasattr(policy, "allowed")
                else None
            )
            for s in self._all_tool_specs:
                # 本轮通过 request_capability / load_tools 动态装载的工具在重建白名单时不被误清掉，
                # 但仍不得突破无人值守严格白名单与 Skill 白名单。
                in_dynamic = s.name in dynamic_names
                if in_dynamic:
                    if strict_allowed is not None and s.name not in strict_allowed:
                        continue
                    if skill is not None and s.name not in skill:
                        continue
                if s.name in allowed or in_dynamic:
                    target.append(s)
        # 就地替换：先清后注册（ToolRegistry 无公开 clear，_tools 是其内部 dict）
        # 渐进披露模式下把 Core 自己注册的常驻 meta 工具（如 request_capability）
        # 一并保留；显式 tool_filter 白名单保持原有语义，不额外塞工具进去。
        _meta_specs: list[Any] = []
        try:
            from yoai.tool_resilience import CORE_ALWAYS, tool_disclosure_enabled
            from yoai.tool_router import tool_route_v2_enabled
            if tool_disclosure_enabled() or v2_on or (
                self.tool_filter is None and skill is None and tool_route_v2_enabled()
            ):
                _all_names = {s.name for s in self._all_tool_specs}
                _meta_specs = [
                    s for s in reg.all()
                    if s.name not in _all_names and s.name in CORE_ALWAYS
                    and (whitelist is None or s.name in whitelist)
                ]
        except Exception:  # noqa: BLE001
            _meta_specs = []
        _bind_fixed_catalog_text(reg)
        # 保前缀缓存：已在 registry 中的工具保持原有相对顺序不动，新工具一律尾部追加；
        # 避免把新工具插到中间导致后续 tools 序列化 token 全部错位、前缀缓存提前失效。
        prev_order = list(getattr(reg, "_tools", {}).keys())
        combined = list(target) + list(_meta_specs)
        by_name: dict[str, Any] = {}
        for spec in combined:
            by_name.setdefault(str(spec.name), spec)
        prev_set = set(prev_order)
        ordered_specs: list[Any] = []
        seen_names: set[str] = set()
        for name in list(prev_order) + list(by_name.keys()):
            if name in by_name and name not in seen_names:
                ordered_specs.append(by_name[name])
                seen_names.add(name)
        reg._tools.clear()
        reg.register_many(ordered_specs)
        self._active_whitelist = set(whitelist) if whitelist is not None else None

    def list_tools(self) -> list[str]:
        """列出当前已注册的工具名。"""
        return [t["name"] for t in self.core.list_tools()]

    # --- 工具热加载（2026-11-24）：旧会话不重启也能用上新工具 ---

    def _scan_plugins(self) -> list[Any]:
        """扫描插件目录，加载新增/变更的插件工具（mtime 去重）。

        插件约定：data_dir/plugins/*.py，导出 ``TOOLS``（ToolSpec 列表）
        或 ``build_tools() -> list[ToolSpec]``。坏插件跳过不反噬主任务，
        并记住失败时的 mtime（文件没再改就不反复重试）。
        """
        import importlib.util

        if self._plugin_dir is None or not self._plugin_dir.is_dir():
            return []
        specs: list[Any] = []
        for path in sorted(self._plugin_dir.glob("*.py")):
            stem = path.stem
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if self._plugin_mtimes.get(stem) == mtime:
                continue   # 未变化，跳过
            try:
                mod_name = f"yoai_plugin_{stem}_{int(mtime)}"
                spec_md = importlib.util.spec_from_file_location(mod_name, path)
                assert spec_md is not None and spec_md.loader is not None
                mod = importlib.util.module_from_spec(spec_md)
                spec_md.loader.exec_module(mod)
                tools = getattr(mod, "TOOLS", None)
                if tools is None and hasattr(mod, "build_tools"):
                    tools = mod.build_tools()
                if not isinstance(tools, list):
                    raise TypeError("插件需导出 TOOLS 列表或 build_tools() 返回列表")
                specs.extend(tools)
                self._plugin_mtimes[stem] = mtime   # 成功才记录；失败记 None 防重试
            except Exception as exc:  # noqa: BLE001 - 坏插件不能拖垮宿主
                _log.warning("plugin %s load failed, disabled: %s", path.name, exc, exc_info=True)
                self._plugin_mtimes[stem] = None
        return specs

    def refresh_tools(self) -> list[str]:
        """重建工具表并注册新增项（diff 只补缺），返回本次新注册的工具名。

        - 插件目录有新/变更文件 → 加载并注册（同名插件工具可热替换）；
        - 插件工具与内置工具重名 → 跳过（不许插件覆盖内核/实操工具）；
        - registry 缺了 _all_tool_specs 里已有的工具（如被过滤器清过）→ 补回。
        """
        added: list[str] = []
        reg = self.core.registry
        try:
            from yoai.tool_resilience import wrap_tool_spec
        except Exception:  # noqa: BLE001
            wrap_tool_spec = lambda s: s  # type: ignore[assignment]
        for spec in self._scan_plugins():
            spec = wrap_tool_spec(spec)
            name = spec.name
            owner = self._plugin_tool_names.get(name)
            if owner is None and reg.has(name):
                continue   # 与非插件工具重名：跳过，禁止插件覆盖内置工具
            # 同步 _all_tool_specs（list_tools 工具与 tool_filter 重建都以它为准）
            self._all_tool_specs = [
                s for s in self._all_tool_specs if s.name != name
            ] + [spec]
            if reg.has(name):
                reg._tools.pop(name)   # 插件工具热替换：先删旧再走正常注册（含校验）
            else:
                added.append(name)
            reg.register(spec)
            # 用户显式安装的插件工具加入会话动态集合，避免后续路由重建把它们当未命中工具裁掉
            self._dynamic_tools.add(name)
            self._plugin_tool_names[name] = owner or "plugin"
        # registry 缺失补回（例如 tool_filter 白名单外清掉、但白名单现已放开）
        active = self._active_whitelist
        missing = [
            s for s in self._all_tool_specs
            if not reg.has(s.name) and (active is None or s.name in active)
        ]
        if missing:
            reg.register_many(missing)
            added.extend(s.name for s in missing if s.name not in added)
        return added

    # --- 写入可观测（阶段A）：透传记忆层统计，不改写入行为 ---
    def reset_write_stats(self) -> None:
        """每轮对话开始前清零，使 last_write_stats 只反映本轮。"""
        if self.temporal_memory is not None and hasattr(self.temporal_memory, "reset_write_stats"):
            self.temporal_memory.reset_write_stats()

    def last_write_stats(self) -> dict[str, Any]:
        """本轮写入统计快照（calls/events/model/fallback/supplement）。

        无时间记忆层时返回全零——保持接口稳定，调用方不必判空。
        """
        if self.temporal_memory is not None and hasattr(self.temporal_memory, "last_write_stats"):
            return self.temporal_memory.last_write_stats()
        from yoai.temporal_memory import TemporalMemory
        return TemporalMemory._empty_write_stats()

    @staticmethod
    def _has_memory_worthy_fact(text: str) -> bool:
        """保守判定：一段用户话里是否有值得记忆的个人事实。

        只防"寒暄/提问被当事实记"，不做完整事实抽取（那是 remember_from_transcript 的事）。
        命中任一：第一人称事实陈述（I'm/I have/my.../我叫/我喜欢）、数字、明确偏好动词。
        """
        import re
        s = text.strip()
        # 中英文事实信号：第一人称所有格/亲属/偏好/居住/工作 + 中文数字（一二三…）。
        # 注意 \b 对中文无效（中文紧邻标点也算边界，但紧跟汉字时 \\b 会失效），故中文模式不用 \b。
        en = re.search(
            r"\b(I'm|I am|I have|I've|I like|I love|I prefer|I work|I live|I'm from|"
            r"my (name|birthday|favorite|favourite|job|home|family|cat|dog|car|hobby)|"
            r"remember that|keep in mind)\b", s, re.IGNORECASE)
        zh = re.search(
            r"(我叫|我(叫|是|有|在|喜欢|爱|住在|住|养|工作在|来自|生日|最爱|偏好|的家)|"
            r"我的(名字|生日|爱好|家人|猫|狗|车|工作|家)|记住|别忘了|请记)", s)
        # 阿拉伯数字或中文数字+亲属/物品量词（如"三个姐妹"）
        num = bool(re.search(r"\d", s)) or bool(re.search(
            r"[一二三四五六七八九十两]\s*(个|位|只|条|本|岁|姐妹|兄弟|孩子|猫|狗)", s))
        if not (en or zh or num):
            return False
        # 有明确事实信号时，短中文句（"我叫小明"）也算；无信号的长句仍需18字符防寒暄误记
        return len(s) >= 4

    def claim_subagent_slots(self, count: int) -> bool:
        """占用本轮子代理派发额度（检查+自增无 await 间隔，并发安全）。

        上限由 YOAI_SUBAGENT_MAX_PER_TURN 控制（subagent.py 解析）；
        超限返回 False，handler 以文本说明拒绝（收据不判失败）。"""
        from yoai.subagent import subagent_max_per_turn
        if self._subagent_turn_count + max(0, int(count)) > subagent_max_per_turn():
            return False
        self._subagent_turn_count += max(0, int(count))
        return True

    def subagent_specs_for_root(self, root) -> list[Any]:
        """为子代理 worktree 隔离重建根绑定工具（以新根的闭包为准）。

        只重建根绑定者：file_*（工作区电池）、shell_run、proj_*（项目模式才有）、
        全部代码工具；其余（记忆/目标/MCP/网络）由调用方保留宿主规格。
        patch_text 在隔离副本里不落主文件改动记录（合并时以结果文本说明）。"""
        from pathlib import Path as _Path
        root_path = _Path(root).resolve()
        rebuilt: list[Any] = []
        host_names = {getattr(s, "name", "") for s in getattr(self, "_all_tool_specs", [])}
        try:
            from yoai.tools_builtin import builtin_tool_specs
            rebuilt += [s for s in builtin_tool_specs(root_path)
                        if s.name in ("file_list", "file_read", "file_create",
                                      "file_patch", "shell_run")]
        except Exception as exc:  # noqa: BLE001 - 重建失败由调用方回退宿主规格
            _log.warning("rebuild root file tools failed, falling back to host specs: %s", exc, exc_info=True)
        if any(n.startswith("proj_") for n in host_names):
            try:
                from yoai.project_tools import project_tool_specs
                rebuilt += project_tool_specs(
                    root_path, getattr(self, "_project_name_value", ""))
            except Exception as exc:  # noqa: BLE001
                _log.warning("rebuild project tools failed: %s", exc, exc_info=True)
        try:
            from yoai.code_tools import code_tool_specs
            rebuilt += code_tool_specs(root_path)
        except Exception as exc:  # noqa: BLE001
            _log.warning("rebuild code tools failed: %s", exc, exc_info=True)
        if "office_doc" in host_names:
            try:
                from yoai.tools_office import office_tool_specs
                rebuilt += office_tool_specs(root_path)
            except Exception as exc:  # noqa: BLE001
                _log.warning("rebuild office tools failed: %s", exc, exc_info=True)
        return rebuilt

    def record_subagent_run(self, data: dict) -> None:
        """子代理跑完后由 subagent.py 回调：把归属记录排队进事件流。

        事件名 subagent_completed，data 含 task/status/tool_calls/
        final_preview/errors。collector 据此把内部运行记进证据，
        前端过程面板据此显示子代理明细行。"""
        self._subagent_events.append(
            YoAiEvent(_YoAiType("subagent_completed"), dict(data)))

    def _summary_system_prompt(self) -> str:
        try:
            from yai_core.kernel.compaction import _SUMMARY_SYSTEM as summary_system
            return summary_system
        except (ImportError, AttributeError) as exc:  # 与 Core 系统指令保持一致的镜像
            _log.debug("core summary prompt unavailable, using built-in mirror: %s", exc)
            return (
                "你是对话摘要器。把给定的对话历史压缩成简洁的中文摘要，务必保留："
                "用户目标与关键约束、已确认的事实与数据、已完成的工具调用及其关键结果、"
                "尚未解决的问题；去掉寒暄与重复。只输出摘要本身，不要分点标题。")

    def model_for_role(self, role: str):
        """取模型编排里某角色绑定的模型代理；普通单供应商路径原样返回主模型。"""
        fn = getattr(self.model, "for_role", None)
        if callable(fn):
            try:
                bound = fn(role)
                if bound is not None:
                    return bound
            except Exception as exc:  # noqa: BLE001 - 角色绑定失败回退主模型
                _log.warning("model_for_role(%s) failed, fallback to primary model: %s", role, exc, exc_info=True)
        return self.model

    async def compact_now(self, instruction: str = "") -> dict[str, Any]:
        """手工 /compact：无视水位，把当前全部可见上下文压成一份摘要并写回记忆。

        返回 {ok, summary, compacted_messages, compacted_chars, summary_chars,
        context_chars_after}；失败/为空返回 {ok: False, error} 不抛异常。"""
        memory = getattr(getattr(self, "core", None), "memory", None)
        plan_fn = getattr(memory, "plan_manual_compaction", None)
        commit_fn = getattr(memory, "commit_compaction", None)
        if not callable(plan_fn) or not callable(commit_fn):
            return {"ok": False, "error": "当前会话不支持上下文压缩"}
        try:
            plan = plan_fn()
            if not plan:
                return {"ok": False, "error": "当前上下文为空，无需压缩"}
            system = self._summary_system_prompt()
            extra = str(instruction or "").strip()
            if extra:
                system += f"\n用户额外要求（必须优先保留）：{extra}"
            from yoai.models.call_ledger import purpose_scope
            with purpose_scope("compaction", role="compaction"):
                resp = await self.model_for_role("compaction").achat(
                    [{"role": "system", "content": system},
                     {"role": "user", "content": plan["text"]}],
                    tools=None, tier="standard")
            summary = (getattr(resp, "content", "") or "").strip()
            if not summary:
                return {"ok": False, "error": "摘要模型返回为空，上下文未改动"}
            commit_fn(summary, plan["hide_from"], plan["hide_until"], reset=True)
            after = sum(len(str(getattr(m, "content", "") or ""))
                        for m in memory.history())
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"压缩失败：{type(exc).__name__}: {exc}"}
        meta = plan.get("meta") or {}
        return {
            "ok": True,
            "summary": summary,
            "compacted_messages": int(meta.get("compacted_messages", 0)),
            "compacted_chars": int(meta.get("compacted_chars", 0)),
            "summary_chars": len(summary),
            "context_chars_after": after,
        }

    async def _compact_memory_if_needed(self):
        """运行前把超水位的旧轮摘要写回记忆覆盖层（增量压缩，见 __init__ 注）。

        与循环内压缩完全等价（同一区间选择与渲染），但摘要进入持久历史的读
        视图后，下轮不再重复摘要；任何失败吞掉返回 None（主任务不受影响，
        循环内压缩仍会按原路径触发）。成功时返回同形态的 CONTEXT_COMPACTED
        事件（附加 written_back=true 供前端/遥测区分写回与单轮压缩）。"""
        policy = getattr(self, "_compaction_policy", None)
        try:
            from yai_core.kernel.compaction import CompactionPolicy
            if not isinstance(policy, CompactionPolicy):
                return None
            memory = getattr(getattr(self, "core", None), "memory", None)
            plan_fn = getattr(memory, "plan_compaction", None)
            commit_fn = getattr(memory, "commit_compaction", None)
            if not callable(plan_fn) or not callable(commit_fn):
                return None
            plan = plan_fn(policy)
            if not plan:
                return None
            system_base = self._summary_system_prompt()
            from yoai.models.call_ledger import purpose_scope
            with purpose_scope("compaction", role="compaction"):
                resp = await self.model_for_role("compaction").achat(
                    [{"role": "system", "content": system_base},
                     {"role": "user", "content": plan["text"]}],
                    tools=None, tier="standard")
            summary = (getattr(resp, "content", "") or "").strip()
            if not summary:
                return None
            commit_fn(summary, plan["hide_from"], plan["hide_until"])
            total_after = sum(len(str(getattr(m, "content", "") or ""))
                              for m in memory.history())
        except Exception as exc:  # noqa: BLE001 - 增强失败不拖垮主任务
            _log.warning("memory compaction enhancement failed, skipped: %s", exc, exc_info=True)
            return None
        from yai_core.types import AgentEvent
        meta = plan.get("meta") or {}
        return AgentEvent(EventType.CONTEXT_COMPACTED, {
            **meta, "summary_chars": len(summary), "parallel_segments": 1,
            "total_chars_after": total_after, "written_back": True,
        })

    async def astream(self, task: str):
        """驱动 Core 执行任务，逐条透出内核事件（不改动事件语义）。"""
        self.reset_write_stats()   # 旁路：本轮写入统计清零
        self._subagent_turn_count = 0   # 子代理派发额度按轮清零
        self._current_task_text = str(task or "")
        self.memory_gate.begin_turn(task)   # 长期记忆门控只认本轮原话
        try:
            self.refresh_tools()   # 插件热加载（无 plugins 目录时零开销）
        except Exception as exc:  # noqa: BLE001 - 热加载失败不反噬主任务
            _log.warning("refresh_tools failed before turn: %s", exc, exc_info=True)
        self._apply_tool_filter(task)
        compacted = await self._compact_memory_if_needed()
        if compacted is not None:
            yield compacted
        final_text = ""

        # 流式增量（thinking / 文本 delta）由 provider 包装层暂存。Core 的 achat
        # 是"await 完才返回"的一次性接口——只有并发轮询才能在模型生成期间实时推 UI。
        # 起后台 poller 每 20ms drain outbox 到 queue；主循环同时消费 Core 事件与 queue。
        # 不改 Core 源码、不碰历史事件语义。
        extra_queue: asyncio.Queue[YoAiEvent] = asyncio.Queue()

        def _outbox_provider():
            """找带 outbox 的真实 provider：core.model 可能是 ExpertModelProvider
            等包装层，thinking/delta 存在其 .base 上（桌面生产路径就是如此）。"""
            node = getattr(self.core, "model", None)
            seen: set[int] = set()
            while node is not None and id(node) not in seen:
                seen.add(id(node))
                if callable(getattr(node, "drain_text", None)) or callable(
                    getattr(node, "drain_thinking", None)
                ):
                    return node
                # 桌面生产走 Suanli → GatewayModelProvider(adapter)，增量在 adapter 上
                next_node = getattr(node, "base", None) or getattr(node, "adapter", None)
                node = next_node
            return None

        def _drain_model_events() -> list[YoAiEvent]:
            try:
                model = _outbox_provider()
                out: list[YoAiEvent] = []
                drain_t = getattr(model, "drain_thinking", None)
                if callable(drain_t):
                    out.extend(YoAiEvent(_YoAiType("thinking"), {"text": t})
                               for t in drain_t() if t)
                drain_x = getattr(model, "drain_text", None)
                if callable(drain_x):
                    out.extend(YoAiEvent(_YoAiType("delta"), {"round": r, "text": t})
                               for r, t in drain_x() if t)
                drain_n = getattr(model, "drain_notices", None)
                if callable(drain_n):
                    out.extend(YoAiEvent(_YoAiType("model_failover"), dict(n or {}))
                               for n in drain_n() if isinstance(n, dict))
                if self._subagent_events:
                    out.extend(self._subagent_events)
                    self._subagent_events = []
                return out
            except Exception as exc:  # noqa: BLE001 - 模型事件排水失败不影响主事件流
                _log.warning("drain model events failed: %s", exc, exc_info=True)
                return []

        async def _poll_outbox() -> None:
            while True:
                for extra in _drain_model_events():
                    await extra_queue.put(extra)
                await asyncio.sleep(0.02)

        # 知识库 + 任务工作台自动注入：都只在有内容时前置，原始任务始终以
        # 【当前请求】 结尾（测试/宿主按这个边界解析）；失败不影响主任务。
        core_task_text = task
        prefix_blocks: list[str] = []
        try:
            board_sid = str((self.change_context or {}).get("session_id") or "default")
            board_block = self.task_board.context_block(board_sid)
            if board_block:
                prefix_blocks.append(board_block)
        except Exception as exc:  # noqa: BLE001 - 工作台注入失败不影响主任务
            _log.warning("task board context block failed: %s", exc, exc_info=True)
        if self._knowledge_context and getattr(self, "knowledge", None) is not None:
            try:
                # 空库短路：正式条目为空时直接零注入，不跑检索也不占上下文。
                _empty_kb = False
                _lister = getattr(self.knowledge, "list_entries", None)
                if callable(_lister):
                    try:
                        _empty_kb = (len(_lister()) == 0)
                    except Exception:  # noqa: BLE001
                        _empty_kb = False
                chars = int(os.environ.get("YOAI_KNOWLEDGE_CONTEXT_CHARS", "800") or 800)
                block = "" if _empty_kb else self.knowledge.context_block(
                    getattr(self, "knowledge_scope", "global"), task, max_chars=max(200, chars))
                if block:
                    prefix_blocks.append(block)
            except Exception as exc:  # noqa: BLE001 - 知识注入失败退回原始任务
                _log.warning("knowledge context block failed, using raw task: %s", exc, exc_info=True)
        if prefix_blocks:
            core_task_text = "\n\n".join(prefix_blocks) + "\n\n【当前请求】\n" + task

        poller = asyncio.create_task(_poll_outbox())
        core_iter = self.core.astream(core_task_text).__aiter__()
        core_task: asyncio.Task | None = None
        queue_task: asyncio.Task | None = None
        tool_trace_items: list[dict[str, Any]] = []
        pending_tool_calls: list[tuple[str, dict[str, Any]]] = []
        try:
            while True:
                # 先清空已就绪的流式增量（实时性优先）
                while not extra_queue.empty():
                    yield extra_queue.get_nowait()
                if core_task is None:
                    core_task = asyncio.create_task(core_iter.__anext__())
                if queue_task is None:
                    queue_task = asyncio.create_task(extra_queue.get())
                done, _ = await asyncio.wait(
                    {core_task, queue_task}, return_when=asyncio.FIRST_COMPLETED
                )
                # 流式增量：取走后重建 task，core_task 不动（绝不取消，避免丢事件）
                if queue_task in done:
                    yield queue_task.result()
                    queue_task = asyncio.create_task(extra_queue.get())
                # Core 事件：取走后重建 task；StopAsyncIteration 表明事件流结束
                if core_task in done:
                    try:
                        event = core_task.result()
                    except StopAsyncIteration:
                        break
                    core_task = asyncio.create_task(core_iter.__anext__())
                    if event.type == EventType.TOOL_CALL and isinstance(event.data, dict):
                        pending_tool_calls.append((
                            str(event.data.get("tool") or event.data.get("name") or ""),
                            event.data.get("arguments") if isinstance(event.data.get("arguments"), dict) else {},
                        ))
                    elif event.type == EventType.TOOL_RESULT and isinstance(event.data, dict):
                        _tname = str(event.data.get("tool") or "")
                        _args: dict[str, Any] = {}
                        for _pi, (_pn, _pa) in enumerate(pending_tool_calls):
                            if _pn == _tname or len(pending_tool_calls) == 1:
                                _args = _pa
                                pending_tool_calls.pop(_pi)
                                break
                        _ok = bool(event.data.get("ok", True))
                        _hint = ""
                        _prev = str(event.data.get("preview") or event.data.get("error") or "")
                        _urls = re.findall(r"https?://[^\s\"',]+", _prev)
                        if not _ok:
                            _hint = _prev[:45]
                        elif _urls:
                            _hint = _urls[0][:60]
                        tool_trace_items.append({
                            "tool": _tname, "arguments": _args, "ok": _ok, "hint": _hint,
                        })
                    if event.type == EventType.DONE:
                        final_text = str((event.data or {}).get("final_text", ""))
                        if tool_trace_items and final_text.strip():
                            try:
                                from pathlib import Path as _P
                                from yoai.history_slim import save_tool_trace
                                _mem = getattr(self.core, "memory", None)
                                _act = getattr(_mem, "_actions", None)
                                _t_dir = _P(_act.path).parent if hasattr(_act, "path") else _P(self._data_dir)
                                _sid = str((self.change_context or {}).get("session_id") or "default")
                                save_tool_trace(_t_dir, _sid, final_text, tool_trace_items)
                            except Exception:  # noqa: BLE001 - 旁路索引失败不影响事件流
                                pass
                    yield event
        finally:
            for t in (core_task, queue_task):
                if t is not None and not t.done():
                    t.cancel()
            poller.cancel()
            try:
                await poller
            except asyncio.CancelledError:
                pass
            # 收尾兜底：最后事件后未 drain 的增量（异常收尾等），补发
            for extra in _drain_model_events():
                yield extra
        # 阶段B/C：确定性补充（失败不能反噬主任务）
        # 不经过工具，所以同样先问长期记忆门控：否定指令或临时安排时不补写。
        try:
            if self.temporal_memory is None:
                return
            # 原话片段索引（默认开启的底层记忆层）：0 模型 token，只存门控授权的原话，
            # 防止模型摘要漏写细节时整轮原话彻底丢失、永不可检索。
            # utterance_index_enabled=False 时（如只读评测/回放环境）完全不写原话 sidecar。
            if self.utterance_index_enabled:
                try:
                    auth_u = self.memory_gate.episodic_transcript(task)
                    if auth_u and auth_u.strip():
                        u_turns = [{"role": "user", "content": auth_u}]
                        if final_text and auth_u == task:
                            u_turns.append({"role": "assistant", "content": final_text})
                        from datetime import datetime as _dt_now
                        self.temporal_memory.remember_utterances(
                            u_turns, session_date=_dt_now.now().date().isoformat()
                        )
                except Exception as exc:  # noqa: BLE001 - 原话索引失败不影响主链路
                    _log.debug("utterance index supplement skipped: %s", exc)
            if not (self.memory_fallback or self.number_supplement):
                return
            self._transcript_supplements(task, final_text)
        finally:
            self.memory_gate.end_turn()

    def _transcript_supplements(self, task: str, final_text: str) -> None:
        def _turns(authorized: str) -> list[dict[str, str]]:
            # 只把门控允许的那部分用户原话交给规则抽取；整轮都被允许时才带上助手回复
            # （临时安排那一轮，助手回复复述的也是临时安排）。
            turns = [{"role": "user", "content": authorized}]
            if final_text and authorized == task:
                turns.append({"role": "assistant", "content": final_text})
            return turns

        # 阶段B：模型本轮一个都没记 + 用户话有事实信号 → 规则兜底
        if (self.memory_fallback
                and self.last_write_stats()["events"] == 0
                and self._has_memory_worthy_fact(task)):
            authorized = self.memory_gate.authorized_transcript(task, "memory_fallback")
            if authorized and self._has_memory_worthy_fact(authorized):
                try:
                    self.temporal_memory.remember_from_transcript(_turns(authorized))
                except Exception as exc:  # noqa: BLE001 - 记忆回填失败不拖垮回复
                    _log.warning("temporal memory remember failed: %s", exc, exc_info=True)
        # 阶段C：无条件叠加数字事实（内部按 existing 去重，不重复写）
        if self.number_supplement:
            authorized = self.memory_gate.authorized_transcript(task, "number_supplement")
            if authorized:
                try:
                    self.temporal_memory.supplement_number_facts(_turns(authorized))
                except Exception as exc:  # noqa: BLE001 - 数字事实回填失败不拖垮回复
                    _log.warning("temporal memory number supplement failed: %s", exc, exc_info=True)

    @staticmethod
    def is_done(event: Any) -> bool:
        """事件是否为任务完成。"""
        return event.type == EventType.DONE
