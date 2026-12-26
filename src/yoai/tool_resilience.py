"""工具调用韧性（2026-12-21）：失败恢复与渐进披露。

解决的问题：
- 临时性工具错误（超时、断网、429/5xx）以前直接回灌给模型，小模型常常原样重试
  或干脆放弃。这里对**只读工具 + 临时性错误**做有限次自动重试，并把确定失败
  转成带修复建议的错误，避免模型盲试。
- 写/执行类工具副作用未知，绝不自动重试，只补充「先核实状态再决定」的提示。
- 工具多到几十个时，小模型容易被 schema 淹没。可通过 ``YOAI_TOOL_DISCLOSURE=1``
  开启渐进披露：只常驻核心工具，其余工具用 ``find_tools`` 搜索、``load_tools``
  按需装载。默认关闭：实测 schema 明显变小，但小样本下工具选择正确率尚未稳定超过
  全量模式，待更多样本/调优后再默认开启。

不修改 Core 内核：只包装 ToolSpec.handler，或调整 YoAi 自己维护的 registry 可见集。
"""
from __future__ import annotations

import functools
import inspect
import json
import os
import re
import time
from dataclasses import replace
from typing import Any

_TRANSIENT_RE = re.compile(
    r"timed?\s*out|timeout|connection\s+(?:reset|refused|aborted|closed)|"
    r"temporar(?:y|ily)|rate[ -]?limit|too many requests|429|"
    r"502|503|504|network|dns|remote end closed|broken pipe|"
    r"connection error|service unavailable|try again",
    re.IGNORECASE,
)
_VALIDATION_RE = re.compile(
    r"TypeError|ValueError|KeyError|validation|invalid|missing|required|"
    r"unexpected keyword|参数|必填|类型错误",
    re.IGNORECASE,
)
_PERMISSION_RE = re.compile(
    r"PermissionError|Permission denied|not allowed|access denied|"
    r"权限|拒绝|禁止",
    re.IGNORECASE,
)
_NOT_FOUND_RE = re.compile(
    r"FileNotFoundError|No such file|not found|does not exist|不存在|找不到",
    re.IGNORECASE,
)


def tool_resilience_enabled() -> bool:
    """默认开启；``YOAI_TOOL_RESILIENCE=0`` 可关闭。"""
    return os.environ.get("YOAI_TOOL_RESILIENCE", "1").strip().lower() not in (
        "0", "off", "false", "no",
    )


def tool_disclosure_enabled() -> bool:
    """渐进披露默认关闭（2026-12-21 小样本评测：schema 约减 59%，但工具选择正确率
    尚未稳定超过全量模式）；``YOAI_TOOL_DISCLOSURE=1`` 开启。"""
    return os.environ.get("YOAI_TOOL_DISCLOSURE", "0").strip().lower() in (
        "1", "on", "true", "yes",
    )


def _env_int(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(low, min(high, int(raw)))
    except ValueError:
        return default


def _env_float(name: str, default: float, low: float, high: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(low, min(high, float(raw)))
    except ValueError:
        return default


def max_retries() -> int:
    """只读工具遇到临时性错误时的额外重试次数（默认 2）。"""
    return _env_int("YOAI_TOOL_RETRY_ATTEMPTS", 2, 0, 4)


def retry_delay() -> float:
    """首次重试等待秒数，之后线性递增（默认 0.4 秒）。"""
    return _env_float("YOAI_TOOL_RETRY_DELAY", 0.4, 0.0, 5.0)


def is_transient_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError, InterruptedError)):
        return True
    text = f"{type(exc).__name__}: {exc}"
    return bool(_TRANSIENT_RE.search(text))


def failure_guidance(tool: str, exc: BaseException) -> str:
    """按错误类型给模型一条下一步建议，而不是只说「失败了」。"""
    text = f"{type(exc).__name__}: {exc}"
    if _PERMISSION_RE.search(text):
        return "权限被拒绝：不要绕过权限或换路径试探，直接向用户说明限制并给出替代方案。"
    if _NOT_FOUND_RE.search(text):
        return "先确认路径/名称/ID 是否存在（例如用 file_list、glob_files、grep_search 或对应查询工具），再决定是否重试。"
    if _VALIDATION_RE.search(text):
        return "检查参数是否符合工具 schema（必填项、类型、枚举值），修正后再调用一次，不要原样重放。"
    if _TRANSIENT_RE.search(text):
        return "这是临时性错误，可稍后重试或改用等价的备用方式；仍失败就如实报告，不要反复刷同一调用。"
    return "先根据错误信息检查当前真实状态，再修复或如实说明；不要原样重复调用。"


def is_readonly_tool(name: str) -> bool:
    try:
        from yoai.bootstrap import READONLY_ALLOWED
        if name in READONLY_ALLOWED:
            return True
    except Exception:  # noqa: BLE001 - 导入失败时退回保守名单
        pass
    return name in {
        "list_tools", "find_tools", "get_task_plan",
        "file_list", "file_read", "file_ro_inspect",
        "web_search", "web_fetch", "now", "read_tool_output",
    }


def _format_failure(tool: str, exc: BaseException, retries: int, readonly: bool) -> RuntimeError:
    base = f"{type(exc).__name__}: {exc}"
    if retries > 0:
        base = f"{base}（已自动重试 {retries} 次仍失败）"
    prefix = "" if readonly else "写/执行类工具可能有副作用，确认实际状态前不要重复调用。"
    return RuntimeError(f"{base}。{prefix}{failure_guidance(tool, exc)}")


def wrap_tool_spec(spec: Any) -> Any:
    """包装单个 ToolSpec.handler：只读临时错误有限重试，失败附加修复提示。"""
    handler = getattr(spec, "handler", None)
    if handler is None or getattr(spec, "source", "native") in ("code", "composite"):
        return spec
    if getattr(handler, "_yoai_resilient", False):
        return spec
    name = str(getattr(spec, "name", "") or "tool")
    readonly = is_readonly_tool(name)
    retries = max_retries() if readonly else 0
    delay = retry_delay()
    if inspect.iscoroutinefunction(handler):
        @functools.wraps(handler)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            attempt = 0
            while True:
                try:
                    return await handler(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001 - 统一转成可行动的失败信息
                    if (attempt < retries and is_transient_error(exc)
                            and tool_resilience_enabled()):
                        await _async_sleep(delay * (attempt + 1))
                        attempt += 1
                        continue
                    if not tool_resilience_enabled():
                        raise
                    raise _format_failure(
                        name, exc, attempt if readonly else 0, readonly) from exc
    else:
        @functools.wraps(handler)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            attempt = 0
            while True:
                try:
                    result = handler(*args, **kwargs)
                    return result
                except Exception as exc:  # noqa: BLE001
                    if (attempt < retries and is_transient_error(exc)
                            and tool_resilience_enabled()):
                        if delay > 0:
                            time.sleep(delay * (attempt + 1))
                        attempt += 1
                        continue
                    if not tool_resilience_enabled():
                        raise
                    raise _format_failure(
                        name, exc, attempt if readonly else 0, readonly) from exc
    wrapped._yoai_resilient = True  # type: ignore[attr-defined]
    return replace(spec, handler=wrapped)


async def _async_sleep(seconds: float) -> None:
    if seconds > 0:
        import asyncio
        await asyncio.sleep(seconds)


def wrap_specs_resilient(specs: list[Any]) -> list[Any]:
    if not tool_resilience_enabled():
        return list(specs)
    return [wrap_tool_spec(s) for s in specs]


# --- 渐进披露：核心常驻工具 + find_tools / load_tools ---

# 小模型最常用的主干工具常驻；其余按需加载，避免几十个 schema 一次淹没。
CORE_ALWAYS: frozenset[str] = frozenset({
    "list_tools", "find_tools", "load_tools", "request_capability",
    "now", "memory_query",
    "remember_fact", "remember_event",
    "create_goal", "complete_goal", "update_goal_steps", "set_goal_status", "list_goals",
    "task_plan_update", "get_task_plan",
    "web_search", "web_fetch",
    "file_list", "file_read", "file_create", "file_patch",
    "spawn_agent", "spawn_agents",
})

# 相近常驻工具的“别用错”提示（2026-12-21）：模型在按需披露下容易拿常驻工具
# 替代未装载/相邻工具（file_list vs file_read、get_task_plan vs task_plan_update、
# memory_query vs kb_query）。把最短区分句追加到描述里，减少选错。
DISAMBIGUATION_HINTS: dict[str, str] = {
    "file_list": "只列出目录条目，不读取文件内容；要读文件内容请用 file_read。",
    "file_read": "读取文本文件内容；只查看目录有哪些文件请用 file_list。",
    "get_task_plan": "只读取当前任务计划；要新增或更新步骤请用 task_plan_update。",
    "task_plan_update": "写入或更新当前任务计划；只查看计划请用 get_task_plan。",
    "memory_query": "只查个人长期记忆/事实/事件；查项目知识库请用 kb_query；查当前业务系统的配置或记录时优先用对应的业务查询工具。",
    "remember_fact": "只记用户明确要求跨会话保存的个人事实；记项目结论/知识请用 kb_write。若当前环境提供专用存储/配置写入工具（如键值或表单写入工具），业务设置与记录的新增和修改应写入该专用工具，不要用 remember_fact 代替。",
    "web_search": "联网搜索关键词用 web_search；抓取指定 URL 正文用 web_fetch。",
    "web_fetch": "抓取指定 URL 的正文用 web_fetch；关键词检索用 web_search。",
}


def _is_write_like_tool(name: str) -> bool:
    n = name.lower()
    return n.startswith(("set_", "write_", "save_", "update_", "put_", "append_")) or any(
        tok in n for tok in ("_set", "_write", "_save", "_update", "_append", "_put")
    )


def _is_read_like_tool(name: str) -> bool:
    n = name.lower()
    return n.startswith(("get_", "list_", "query_", "read_")) or any(
        tok in n for tok in ("_get", "_list", "_query", "_read")
    )


def external_store_hints(external_names: Any) -> dict[str, str]:
    """当宿主提供了成对的外部业务读写工具（小型工具组）时，生成「专用存储优先 + 先读后写」提示。

    背景：外部只传 kv_list/kv_get/kv_set 这类业务工具时，模型常因用户说「改居住城市/记书单」
    而误去调常驻的 memory_query 查个人记忆库，随后不读原键名直接写新中文键，或覆盖掉列表旧项。
    这里只在确认有配套读写工具时加通用描述引导，不影响纯内置桌面会话，也不改工具参数与判分。
    """
    ext = sorted({str(n).strip() for n in (external_names or ()) if str(n or "").strip()})
    if not ext or len(ext) > 8:
        return {}
    write_ext = [n for n in ext if _is_write_like_tool(n)]
    read_ext = [n for n in ext if _is_read_like_tool(n)]
    if not write_ext or not read_ext:
        return {}
    examples = "、".join(ext[:4])
    read_examples = "、".join(read_ext[:2])
    write_hint = (
        f"先读后写：修改或追加前先用配套读取/列表工具（如 {read_examples}）查明现有键名与旧值；"
        "修改已有字段必须沿用原键名（不要自造近义新键）；给清单或计划新增条目时，"
        "先把旧值读出合并成完整值再写入，不要只写新增项覆盖旧值。"
    )
    return {
        **{name: write_hint for name in write_ext},
        "memory_query": (
            f"当前会话的专用业务存储工具（{examples}）是这些业务记录的事实来源："
            "查询或修改这些数据时请直接用其列表/读取工具查明，不要先用个人记忆查询代替。"
        ),
        "remember_fact": (
            f"属于当前专用业务存储工具（{examples}）的数据变更，请调用其配套写入工具并沿用原键名，"
            "不要写入个人长期记忆代替。"
        ),
        "file_list": (
            f"若当前任务要查改的是专用业务存储工具（{examples}）中的配置或记录，"
            "请优先用业务读取工具，不要翻本地目录文件代替。"
        ),
    }


def apply_disambiguation_hints(specs: list[Any], *, external_names: Any = None) -> list[Any]:
    """给易混淆的内置工具与外部读写工具描述加上区分提示（幂等，放首句让目录 summary 也能看到）。"""
    ext_hints = external_store_hints(external_names)
    out: list[Any] = []
    for spec in specs:
        name = str(getattr(spec, "name", ""))
        desc = str(getattr(spec, "description", "") or "")
        prefix_parts: list[str] = []
        hint = DISAMBIGUATION_HINTS.get(name, "")
        ext_hint = ext_hints.get(name, "")
        if ext_hint and ext_hint not in desc:
            prefix_parts.append(ext_hint)
        if hint and hint not in desc:
            prefix_parts.append(hint)
        if prefix_parts:
            spec = replace(spec, description=("\n".join(prefix_parts) + "\n" + desc.strip()).strip())
        out.append(spec)
    return out


# 任务关键词 → 隐藏工具预装载（2026-12-21）：在模型首轮前就把高置信命中工具装好，
# 把“find_tools → load_tools → 调目标工具”的 3 轮压回 1 轮，同时避免相近常驻工具替代。
# 只做高置信关键词；未命中时仍保留 find_tools 的通用兜底（find_tools 也会自动装载命中项）。
PRELOAD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "run_tests": ("测试", "pytest", "单测", "单元测试", "test"),
    "grep_search": ("正则", "grep", "搜索包含", "文本搜索", "全文搜索"),
    "glob_files": ("通配符", "glob", "文件匹配", "按模式列", "*.py", "*.ts"),
    "git_inspect": ("git", "未提交", "工作区改动", "暂存区", "diff"),
    "file_outline": ("大纲", "函数和类", "有哪些定义", "整文件", "outline"),
    "search_symbols": ("符号索引", "符号搜索", "符号定义", "定义位置", "calculate_", "search_symbols"),
    "find_references": ("引用", "谁调用", "调用方", "被哪些文件", "references"),
    "computer_inspect": ("显示器", "桌面", "前台窗口", "截屏", "屏幕信息"),
    "kb_query": ("知识库", "项目记忆", "部署约定"),
    "kb_write": ("记成一条项目知识", "写入知识库", "记下", "项目知识"),
    # kb_delete 属破坏性工具，不做关键词自动预装（仍在 list_tools/显式装载可见）
    "skill": ("技能列表", "已安装", "有哪些技能", "可用技能", "skill"),
    "skill_run": ("运行技能", "技能脚本"),
    "lsp": ("lsp", "语言服务器", "诊断错误", "类型错误", "hover", "跳转定义", "调用层级"),
    "model_compose_blender": ("blender建模", "3d建模", "参数化建模", "三维模型", "柴犬", "手办"),
    "model_compose_web3d": ("网页3d", "three建模", "3d网页", "跑车建模", "网页模型"),
    "blender_run": ("blender", "建模脚本", "bpy"),
    "blender_render": ("渲染", "预览图"),
    "blender_inspect": ("blend", "场景信息", "面数", "材质"),
    "shell_run": ("终端命令", "执行命令", "shell", "npm", "pip"),
    "open_url": ("打开网址", "打开网页", "浏览器打开", "访问 http"),
    "patch_text": ("精确替换", "局部替换", "只改一处"),
}


def _keyword_hit(text: str, keyword: str) -> bool:
    kw = keyword.strip()
    if not kw:
        return False
    if re.fullmatch(r"[A-Za-z0-9_.*-]+", kw):
        return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(kw)}(?![A-Za-z0-9_])",
                              text, re.IGNORECASE))
    return kw.lower() in text.lower()


def auto_preload_names(agent: Any, task: str, *, limit: int = 2) -> list[str]:
    """按用户任务里的高置信关键词预装载隐藏工具；只返回隐藏（当前未可见）工具名。"""
    text = str(task or "")
    if not text.strip():
        return []
    # 注意：不能拿上一轮活跃白名单当“已可见”，否则同一任务第二轮会把预装载项排除掉。
    visible = set(CORE_ALWAYS) | set(getattr(agent, "_dynamic_tools", None) or ())
    all_names = {str(getattr(s, "name", "")) for s in _catalog(agent)}
    scored: list[tuple[int, str]] = []
    for name, keywords in PRELOAD_KEYWORDS.items():
        if name not in all_names or name in visible:
            continue
        hits = [kw for kw in keywords if _keyword_hit(text, kw)]
        if not hits:
            continue
        # 长关键词/多关键词命中更可信；同分按名字稳定排序。
        score = sum(max(1, len(kw)) for kw in hits)
        scored.append((score, name))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [name for _, name in scored[:max(1, limit)]]


def _visible_names(agent: Any) -> set[str]:
    whitelist = getattr(agent, "_active_whitelist", None)
    if whitelist:
        return set(whitelist)
    reg = getattr(getattr(agent, "core", None), "registry", None)
    if reg is not None:
        return {str(getattr(s, "name", "")) for s in reg.all()}
    return set(CORE_ALWAYS)


def _load_dynamic_names(agent: Any, names: list[str]) -> list[str]:
    """把工具名加入本会话动态集合并立即重建工具表（按当前用户任务保留预装载项）。"""
    known = {str(getattr(s, "name", "")) for s in _catalog(agent)}
    accepted = [n for n in names if n in known]
    if not accepted:
        return []
    dynamic = getattr(agent, "_dynamic_tools", None)
    if dynamic is None:
        dynamic = set()
        try:
            setattr(agent, "_dynamic_tools", dynamic)
        except Exception:  # noqa: BLE001
            pass
    dynamic.update(accepted)
    if hasattr(agent, "_apply_tool_filter"):
        try:
            agent._apply_tool_filter(str(getattr(agent, "_current_task_text", "") or ""))
        except Exception:  # noqa: BLE001
            pass
    return accepted


def _catalog(agent: Any) -> list[Any]:
    return list(getattr(agent, "_all_tool_specs", None) or [])


def _tokenize(text: str) -> list[str]:
    text = str(text or "").lower()
    words = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", text)
    out: list[str] = []
    for w in words:
        out.append(w)
        if re.match(r"^[\u4e00-\u9fff]+$", w) and len(w) > 2:
            for n in (2, 3):
                out.extend(w[i:i + n] for i in range(0, len(w) - n + 1))
    return out


# find_tools 意图加权：核心动作词优先于“文件/工具”等泛词，避免搜“删除文件”全是 file_create。
# (触发关键词集合, {工具名: 加分}, 非目标工具得分折减系数)
_SEARCH_INTENT_RULES: tuple[tuple[tuple[str, ...], dict[str, int], float], ...] = (
    (
        ("删除文件", "删掉", "删除", "清理文件", "移除文件", "delete file", "remove file"),
        {"shell_run": 42},
        0.3,
    ),
    (
        ("移动文件", "重命名", "复制文件", "move file", "rename file", "copy file"),
        {"shell_run": 42},
        0.3,
    ),
    (
        ("预览", "打开文件", "看看效果", "看效果", "渲染效果", "预览图片", "的效果", "open file", "preview"),
        {"open_url": 44, "browser_ctl": 38, "shell_run": 32},
        0.5,
    ),
    (
        ("点网页", "网页自动化", "浏览器自动化", "自动填表", "browser automation"),
        {"browser_ctl": 42},
        0.5,
    ),
    (
        ("生成word", "生成excel", "合并pdf", "拆分pdf", "pdf合并", "word转pdf", "office", ".docx", ".xlsx"),
        {"office_doc": 42},
        0.5,
    ),
)

_SEARCH_GENERIC_TOKENS = {"文件", "工具", "功能", "东西", "能力", "系统", "电脑", "操作"}


def search_tool_specs(agent: Any, query: str, limit: int = 8) -> list[dict[str, Any]]:
    """按名称/描述/动作意图给工具打分，供 find_tools 与测试复用。"""
    q = str(query or "").strip().lower()
    tokens = _tokenize(q)
    if not tokens:
        return []
    visible = set(getattr(agent, "_active_whitelist", None) or ())
    active_rules = [
        (targets, decay)
        for kws, targets, decay in _SEARCH_INTENT_RULES
        if any(kw in q for kw in kws)
    ]
    scored: list[tuple[int, str, Any]] = []
    for spec in _catalog(agent):
        name = str(getattr(spec, "name", "") or "")
        desc = str(getattr(spec, "description", "") or "")
        hay_name = name.lower()
        hay = f"{name} {desc}".lower()
        score = 0
        if q and q == hay_name:
            score += 100
        elif q and q in hay_name:
            score += 40
        elif q and q in hay:
            score += 18
        for tok in set(tokens):
            if tok in _SEARCH_GENERIC_TOKENS:
                if tok in hay:
                    score += 1
                continue
            if tok in hay_name:
                score += 8
            elif tok in hay:
                score += 3
        if score > 0 or active_rules:
            for targets, decay in active_rules:
                if name in targets:
                    score += targets[name]
                else:
                    score = int(score * decay)
        if score <= 0:
            continue
        scored.append((score, name, spec))
    scored.sort(key=lambda item: (-item[0], item[1]))
    out: list[dict[str, Any]] = []
    try:
        top = max(1, min(20, int(limit)))
    except (TypeError, ValueError):
        top = 8
    for score, name, spec in scored[:top]:
        item: dict[str, Any] = {
            "name": name,
            "description": " ".join(str(getattr(spec, "description", "") or "").split())[:180],
            "score": score,
        }
        if tool_disclosure_enabled():
            item["loaded"] = visible and name in visible
            item["requires_load"] = not (visible and name in visible)
        out.append(item)
    return out


def tool_discovery_specs(agent_getter: Any) -> list[Any]:
    """find_tools / load_tools：渐进披露的搜索与装载入口。"""
    from yai_core import build_spec

    def find_tools(query: str, limit: int = 8) -> str:
        """按名称/描述/动作意图搜索工具并自动装载命中的隐藏工具。觉得当前工具不足（如删/移动文件、预览本地文件、浏览器或Office操作）必须先查再下结论，不要直接对用户说没有该工具。若已知目标工具名可直接点名调用（自动装载）。"""
        agent = agent_getter()
        matches = search_tool_specs(agent, query, limit=limit)
        if not matches:
            return json.dumps({"matches": [], "hint": "没有匹配的工具，可换关键词或调用 list_tools 查看全部。"},
                              ensure_ascii=False)
        # 按需披露或工具路由 V2：搜索命中的隐藏工具直接自动装载，省掉“再调一次 load_tools”的轮次。
        auto_loaded: list[str] = []
        from yoai.tool_router import tool_route_v2_enabled
        v2 = tool_route_v2_enabled() and getattr(agent, "tool_filter", None) is None
        if tool_disclosure_enabled() or v2:
            visible = _visible_names(agent)
            hidden = [m["name"] for m in matches if m["name"] not in visible][:(6 if v2 else 3)]
            if hidden:
                auto_loaded = _load_dynamic_names(agent, hidden)
                visible = _visible_names(agent)
                for item in matches:
                    item["loaded"] = item["name"] in visible
                    item["requires_load"] = not item["loaded"]
        payload: dict[str, Any] = {"matches": matches}
        if auto_loaded:
            payload["auto_loaded"] = auto_loaded
            payload["hint"] = (
                "命中的工具已自动装载（见 auto_loaded），下一轮请直接按名字调用目标工具；"
                "不要就同一意图再次重复调用 find_tools 或 load_tools。"
            )
        elif matches:
            payload["hint"] = (
                "以上匹配工具可直接按名字调用（未在本次 tools 列表中的会自动按需装载），"
                "例如删文件用 shell_run 的 cmd /c del、预览本地文件用 open_url 传绝对路径。"
                if any(m["name"] in ("shell_run", "open_url", "browser_ctl") for m in matches[:3])
                else "命中的工具可直接按名字调用（系统支持按需自动装载）；不匹配可换更具体的动词关键词重搜。"
            )
        return json.dumps(payload, ensure_ascii=False)

    def load_tools(names: list[str] | str) -> str:
        """显式装载隐藏工具查看/准备调用（高危或需先看参数 schema 的工具用）。普通已知工具可直接点名调用。"""
        agent = agent_getter()
        raw = names
        if isinstance(raw, str):
            text = raw.strip()
            if text.startswith("["):
                try:
                    parsed = json.loads(text)
                    raw = parsed if isinstance(parsed, list) else [text]
                except Exception:  # noqa: BLE001
                    raw = re.split(r"[,，\s]+", text)
            else:
                raw = re.split(r"[,，\s]+", text)
        if not isinstance(raw, (list, tuple, set)):
            raw = [raw]
        known = {str(getattr(s, "name", "")) for s in _catalog(agent)}
        requested = [str(n).strip() for n in raw if str(n).strip()]
        if not requested:
            return json.dumps({"error": "names 不能为空；请传一个或多个工具名。"}, ensure_ascii=False)
        accepted = [n for n in requested if n in known]
        unknown = [n for n in requested if n not in known]
        try:
            _load_dynamic_names(agent, accepted)
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": f"装载失败：{type(exc).__name__}: {exc}"},
                              ensure_ascii=False)
        reg = getattr(getattr(agent, "core", None), "registry", None)
        visible_now = (
            sorted(str(getattr(s, "name", "")) for s in reg.all())
            if reg is not None
            else sorted(set(getattr(agent, "_active_whitelist", None) or ()))
        )
        return json.dumps({
            "loaded": accepted,
            "unknown": unknown,
            "visible_now": visible_now,
            "hint": ("工具已装载，下一轮可直接调用。" if accepted
                     else "没有可装载的工具名，请先调用 find_tools 搜索。"),
        }, ensure_ascii=False)

    return [build_spec(find_tools), build_spec(load_tools)]


# --- Core 工具聚焦护栏（2026-12-21）---
# 桌面默认工具已超过 80（基础 77 + 定时任务 7 + 业务任务 7），Core 会进入
# schema 聚焦：先让模型从目录里挑本轮要用的工具，只注入选中的 schema。
# 小模型/聚焦调用可能漏选 web_search 等基础能力，随后模型只看到常驻的
# request_capability，而 YoAi 的 discovery 是空目录，无法补回 → 误报缺失。
# 这里在聚焦结果上固定保留核心能力；即使将来 MCP/插件把工具数推高也不丢。
FOCUS_PINNED_TOOLS: tuple[str, ...] = (
    "web_search", "web_fetch", "memory_query",
    "list_tools", "find_tools", "load_tools",
    "file_list", "file_read", "file_create", "file_patch",
)


def install_focus_guard(core: Any) -> bool:
    """包装 Core loop 的 _focus_tool_schemas，给聚焦结果钉住基础工具。

    只在聚焦实际裁剪（focused_names 非 None）时生效；预算内全量注入不受影响。
    用私有方法是因为 Core 0.62.7 没有公开的聚焦钩子；已由 core.lock.json 锁版，
    找不到方法时静默跳过，不拖垮构造。返回是否安装成功。
    """
    loop = getattr(core, "_loop", None)
    if loop is None or getattr(loop, "_yoai_focus_guard", False):
        return False
    orig = getattr(loop, "_focus_tool_schemas", None)
    if not callable(orig):
        return False

    async def wrapped(task: str, tier_counts: Any = None):
        schemas, focused_names, decision = await orig(task, tier_counts)
        if focused_names is None or not decision:
            return schemas, focused_names, decision
        reg = getattr(loop, "registry", None)
        if reg is None:
            return schemas, focused_names, decision
        pinned = [
            name for name in FOCUS_PINNED_TOOLS
            if name not in focused_names and reg.has(name)
        ]
        if not pinned:
            return schemas, focused_names, decision
        next_names = list(focused_names) + pinned
        with_meta = getattr(loop, "_with_meta_schemas", None)
        if callable(with_meta):
            schemas = with_meta(reg.schemas_for(next_names))
        else:
            schemas = reg.schemas_for(next_names)
        new_decision = dict(decision)
        new_decision["selected"] = [
            s.get("function", {}).get("name") for s in schemas
        ]
        new_decision["yoai_pinned"] = pinned
        return schemas, next_names, new_decision

    loop._yoai_focus_guard = True  # type: ignore[attr-defined]
    loop._focus_tool_schemas = wrapped  # type: ignore[attr-defined]
    return True