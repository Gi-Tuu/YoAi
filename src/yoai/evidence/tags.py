"""证据能力标签补全：文本标签之外，再用"实际调了什么工具"和"上一轮在做什么"补上。

背景（2026-11-27 真实数据）：78 条证据里 43 条没有能力标签，全部回退到根节点，
RSI 不知道新分支该长在哪。其中：
- 17 条明明调了文件 / 记忆工具——标签只看用户原话，没看实际执行；
- 15 条是"？""！""现在呢？""再试一次"这类接话短句——单看这一句分不出任务。

补全规则（优先级从高到低，来源逐条记进 ``tag_sources``，可追溯）：
1. ``text``：用户原话按词典命中（evolution/fingerprint.py，与路由同一套）；
2. ``tool``：本轮真实 TOOL_CALL 的工具名 → 能力标签（见 ``TOOL_TAGS``）；
3. ``inherited``：前两步都没标签、且是接话短句（≤5 字）时，继承同一会话上一条证据的标签（chat 除外）。
   有直接证据（1、2）就不继承；长句不继承（长句是新话题的可能性大）。

做法参照对话系统里常见的"上下文继承 / 槽位沿用"（dialogue state carry-over）：
短的省略句默认沿用上一轮的意图，除非本句自己给出了新意图。

只影响**证据上的标签**（看板、归因、试用、回滚用）；路由仍只看原话
（路由发生在工具调用之前，看不到工具；接话句继承目前也不进路由）。
纯函数、零依赖，回填脚本可直接按文件加载。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

# 工具名 → 能力标签。只放"用了就说明在做这件事"的工具；
# shell_run / now / list_tools / request_capability 等通用工具不映射，避免误标。
TOOL_TAGS_EXACT: dict[str, str] = {
    "memory_query": "memory",
    "remember_fact": "memory", "recall_fact": "memory",
    "list_facts": "memory", "forget_fact": "memory",
    # remember_event 与 remember_fact 受同一道长期记忆门控管
    # （agent._with_memory_gate），漏了它，被门控拦下的事件写入就仍然丢标签。
    "remember_event": "memory",
    "web_search": "research", "web_fetch": "research",
    # 代码工具（2026-12-13）：用了就说明在做编码任务，进 coding 桶（与 classify 固定表同口径）
    "grep_search": "coding", "glob_files": "coding", "patch_text": "coding",
    "git_inspect": "coding", "git_status": "coding", "git_diff": "coding", "run_tests": "coding",
    "file_outline": "coding", "search_symbols": "coding", "find_references": "coding",
    "lsp": "coding",
    "lsp_diagnostics": "coding", "lsp_hover": "coding", "lsp_definition": "coding",
    "lsp_references": "coding", "lsp_rename": "coding", "lsp_outline": "coding", "lsp_call_hierarchy": "coding", "lsp_workspace_symbols": "coding",
    "revert_file_change": "files",     # 按改动记录恢复文件（files 桶看待）
    # 电脑操作底座（2026-12-16）：看屏/动键鼠/窗口 → computer 桶
    "computer_inspect": "computer",
    "computer_action": "computer",
    "screen_info": "computer", "screen_capture": "computer",
    "window_list": "computer", "desktop_tree": "computer",
    "mouse_action": "computer", "key_action": "computer",
    "window_action": "computer", "computer_batch": "computer", "computer_task": "computer",
    # Blender 建模工具链 → modeling 桶
    "blender_info": "modeling", "blender_inspect": "modeling",
    "blender_run": "modeling", "blender_render": "modeling",
    "model_compose_blender": "modeling", "model_compose_web3d": "modeling",
}
TOOL_TAG_PREFIXES: tuple[tuple[str, str], ...] = (
    ("file_", "files"),      # file_list / file_read / file_create / file_patch / file_ro_*
    ("proj_", "files"),      # proj_read / proj_write / proj_list
)

# 归一后（去标点空白）不超过 5 个字符才算接话短句。2026-11-27 用真实数据定的：
# "这次好了吗"=5、"什么情况"=4 是接话；"测试一下流式效果"=8、"如果让你自己改UI可行吗"=12 是新话题，
# 阈值 12 时这两句被错误继承。宁可少继承，不要错继承。
FOLLOW_UP_MAX_CHARS = 5
# 不继承的标签：问候是开场白不是任务，"你好"之后的"再试一次"并不是在闲聊
NON_INHERITABLE = frozenset({"chat"})

SOURCE_TEXT = "text"
SOURCE_TOOL = "tool"
SOURCE_INHERITED = "inherited"
#: 门控拦下的调用（2026-12-09）：Core 只在 gate 通过之后才发 TOOL_CALL，
#: 被拒的调用没有该事件 → 采集器拿不到工具名 → 这类轮次掉进 (untagged)。
#: 用门控自己的记录补回来，来源单独记成 "gate"，看板上可追溯。
SOURCE_GATE = "gate"


def tool_tags(tool_calls: Iterable[str]) -> tuple[str, ...]:
    tags: set[str] = set()
    for name in tool_calls or ():
        name = str(name)
        if name in TOOL_TAGS_EXACT:
            tags.add(TOOL_TAGS_EXACT[name])
            continue
        for prefix, tag in TOOL_TAG_PREFIXES:
            if name.startswith(prefix):
                tags.add(tag)
                break
    return tuple(sorted(tags))


def _compact(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in text if ch.isalnum() or "一" <= ch <= "鿿")


def is_follow_up(task: str) -> bool:
    """接话短句：去掉标点后很短（含纯标点"？""！"）。"""
    return len(_compact(task)) <= FOLLOW_UP_MAX_CHARS


def enrich_tags(
    task: str,
    text_tags: Iterable[str],
    tool_calls: Iterable[str] = (),
    previous_tags: Iterable[str] = (),
    blocked_tools: Iterable[str] = (),
) -> tuple[tuple[str, ...], dict[str, str]]:
    """返回 (标签, {标签: 来源})。文本标签永远保留，来源按优先级记最先命中的那个。

    ``blocked_tools``：被长期记忆门控拦下的工具名。这些调用在 Core 里**没有**
    TOOL_CALL 事件（gate 先于 TOOL_CALL 判定），只能由门控自己的记录补回来；
    补回来的标签来源记成 ``gate``，和真实执行过的 ``tool`` 区分开。
    """
    sources: dict[str, str] = {}
    for tag in text_tags or ():
        sources.setdefault(str(tag), SOURCE_TEXT)
    for tag in tool_tags(tool_calls):
        sources.setdefault(tag, SOURCE_TOOL)
    for tag in tool_tags(blocked_tools):
        sources.setdefault(tag, SOURCE_GATE)
    if not sources and is_follow_up(task):
        for tag in previous_tags or ():
            if str(tag) not in NON_INHERITABLE:
                sources.setdefault(str(tag), SOURCE_INHERITED)
    return tuple(sorted(sources)), dict(sorted(sources.items()))


def previous_session_tags(items: Iterable[Any], session_id: str, *, before: str = "") -> tuple[str, ...]:
    """同一会话里时间最近（且早于 ``before``）那条证据的标签；接受证据对象或 dict。"""
    if not session_id:
        return ()
    best_time, best_tags = "", ()
    for item in items or ():
        get = item.get if isinstance(item, dict) else (lambda k, d=None, _i=item: getattr(_i, k, d))
        if get("session_id") != session_id or get("sample_class", "evolution") != "evolution":
            continue
        created = str(get("created_at", "") or "")
        if before and created >= before:
            continue
        if created > best_time:
            best_time, best_tags = created, tuple(get("fingerprint_tags") or ())
    return best_tags


# ---- 网关错误：Provider 把网关异常转成 "[模型网关错误] ..." 文本返回，Core 仍报 status=ok ----
GATEWAY_ERROR_PREFIX = "[模型网关错误]"
_GATEWAY_RE = re.compile(r"^\s*" + re.escape(GATEWAY_ERROR_PREFIX))


def gateway_error(final_text: str) -> dict[str, str] | None:
    """最终回复**以**网关错误前缀开头时，返回一条 gateway 阶段的错误；否则 None。

    只认开头，不认正文里提到——模型在解释问题时可能引用这几个字。
    """
    if final_text and _GATEWAY_RE.match(final_text):
        return {"stage": "gateway", "error": final_text.strip()[:300]}
    return None
