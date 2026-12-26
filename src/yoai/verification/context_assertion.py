"""YoAi 个人事实的状态断言 —— 验收"记住 X"类任务的副作用是否真的落盘。

设计原则：查真实 PersonalContext 状态，不看模型自评、不看工具回执文本。

策略（宽松匹配，容忍模型改写 key）：
- 从目标文本里找"记住/记下/保存"等意图；
- 提取引号内的值或"是/为/叫"后面的值；
- 查 context.list_all() 的 value 是否包含该值 → verified_success；
- 有记忆意图但找不到对应落盘 → verified_failure（硬证据：状态没达成）；
- 目标无可验证的记忆意图 → not_verifiable（不假装验收）。

这是 StateAssertionVerifier 的 assertion 工厂：assertion = make_context_assertion(context)
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from yai_core.types import Evidence

from yoai.verification.verifiers import _REMEMBER_WORDS

# 从"记住：我的城市是杭州"/"记住 X 叫 Y"/"记住「偏好」为深色"里抽 value
# 系词"为"要排除"什么为"里的那个"为"（问句），否则会抽出整句问句当值。
_VALUE_PATTERNS = (
    r"(?<!么)[是为叫]\s*([^\s，,。；;]{1,30})",
    r"[「\"']([^」\"']{1,30})[」\"']",
    r"[:：]\s*([^\s，,。；;]{1,30})",
)

# 2026-12-09：工单式任务里的"验收：…"段落不是记忆目标。
# 真实案例："回忆并复述你当前记住的关于我偏好的事实…验收：给出可核对的事实条目"
# 被误抽成状态断言 → verified_failure，污染 RSI 成功率。
_META_SECTION = re.compile(
    r"(?:^|\n)\s*(?:验收|要求|约束|验收标准|输出格式|注意事项)\s*[:：]?.*$",
    re.MULTILINE,
)
# 回顾性表述（"记住的…事实""还记得吗"）不是写入意图
_RECALL_ONLY = re.compile(r"(?:记住|记得|记下)的(?:关于|事实|内容|东西|事)")
# 疑问句不是写入意图。真实案例（2026-12-09 采样）："再写一段，讲讲为什么聊天记录需要脱敏"
# 里的"记录"只是普通名词，"为什么"的"为"又被当成系词 → 抽出"什么聊天记录需要脱敏"
# 当作待核对的值 → 个人事实里当然没有 → verified_failure，污染 writing 标签成功率。
_QUESTION = re.compile(
    r"为什么|为何|什么是|怎么|如何|哪些|哪个|哪种|是否|是不是|有没有|多少|多久|多长"
    r"|[？?]"
)
# 2026-12-26 真实案例：「用 save_as 保存为 cat.blend」里的「保存」命中 _REMEMBER_WORDS，
# 抽出文件名 cat.blend 去查个人事实表 → 当然不存在 → 假 verified_failure → guard[repair] 强行写
# remember_fact 被记忆门拒绝 → 覆盖了本来「搞定 ✅」的正确主回答。文件/产物落盘不是长期记忆意图。
_FILE_SAVE_CONTEXT = re.compile(
    r"save_as|另存为|保存(?:为|到|在|至|成)?\s*[^\s，,。；;]*\.[A-Za-z0-9]{2,5}"
    r"|保存(?:文件|工程|项目|脚本|代码|图片|文档|表格|模型|结果到)"
    r"|[A-Za-z]:\\[^\s，,。；;]+"
)
_FILE_NAME_LIKE = re.compile(
    r"\.(?:blend|png|jpe?g|svg|py|txt|md|json|csv|xlsx?|pdf|docx|pptx|html|mp4|mp3|obj|stl|glb|zip)$",
    re.IGNORECASE,
)


def _goal_for_assertion(goal: str) -> str:
    """去掉元指令段落，只留真正的任务正文供记忆意图判定与取值。"""
    return _META_SECTION.sub("", goal).strip()


def make_context_assertion(context: Any):
    """构造一个查询真实 context 状态的断言函数。"""
    def assertion(
        goal: str,
        evidence: Sequence[Evidence],
        metadata: Mapping[str, Any],
    ) -> tuple[str, str, float]:
        goal_clean = _goal_for_assertion(goal)
        if not any(w in goal_clean for w in _REMEMBER_WORDS):
            return ("not_verifiable", "目标无可硬验证的记忆意图，状态断言跳过", 0.0)
        # 文件/路径「保存」是产物落盘，不是个人事实写入（除非用户同时明确说了「记住/牢记」）
        if _FILE_SAVE_CONTEXT.search(goal_clean) and not any(w in goal_clean for w in ("记住", "牢记", "记下")):
            return ("not_verifiable", "目标是文件/产物保存而非个人事实写入，状态断言跳过", 0.0)
        # 疑问句不是写入要求："讲讲为什么聊天记录需要脱敏"里的"记录"是普通名词。
        # 不排除的话会抽出整句问句当待核对的值 → 个人事实里没有 → 假的失败。
        if _QUESTION.search(goal_clean):
            return ("not_verifiable", "目标是疑问句，不是长期记忆写入要求，状态断言跳过", 0.0)
        # 2026-12-09：同一套长期记忆门控判断——"别记住 / 只用于这次"不是写入意图，
        # 引号里或转述的"记住"也不是用户本人的要求，都不能拿来判"没落盘 = 失败"。
        from yoai.capabilities import _QUOTED, classify_turn
        intent = classify_turn(goal_clean)
        if intent.negated:
            return ("not_verifiable", "用户本轮要求不要长期记住，状态断言跳过", 0.0)
        unquoted = _QUOTED.sub(" ", goal_clean)
        reported_only = (not intent.explicit) and any("转述" in r for r in intent.reasons)
        if reported_only or not any(w in unquoted for w in _REMEMBER_WORDS):
            return ("not_verifiable", "'记住'只出现在引号或转述里，不是本人的写入要求，状态断言跳过", 0.0)
        # 回顾性表述（"记住的…事实"）只读不写，不能当状态断言
        if _RECALL_ONLY.search(goal_clean) and not re.search(
            r"(?:记住|记下|记录|牢记)\s*[:：]|[「\"'][^」\"']+[」\"']\s*(?:为|是|叫)",
            goal_clean,
        ):
            return ("not_verifiable", "目标为回顾而非写入，状态断言跳过", 0.0)

        facts = context.list_all() if hasattr(context, "list_all") else {}
        if not isinstance(facts, dict):
            return ("not_verifiable", "个人事实状态不可读", 0.0)

        values = [str(v) for v in facts.values()]
        candidates: list[str] = []
        for pattern in _VALUE_PATTERNS:
            candidates.extend(re.findall(pattern, goal_clean))
        candidates = [c.strip("。；;，, ") for c in candidates if c.strip()]
        # 候选值若全是文件名/路径形态，属于产物标识而非个人事实值，跳过个人事实断言
        if candidates and all(_FILE_NAME_LIKE.search(c) or "\\" in c or "/" in c for c in candidates):
            return ("not_verifiable", "候选值为文件/路径标识而非个人事实值，状态断言跳过", 0.0)

        if not candidates:
            # 无法从目标抽出具体值 → 不硬判失败（可能模型自由发挥），诚实跳过
            return ("not_verifiable", "无法从目标提取可核对的具体值", 0.0)

        # 任一候选值真实落在 facts 的 value 中 → 状态达成
        for c in candidates:
            if any(c in v or v in c for v in values if v):
                return (
                    "verified_success",
                    f"状态断言通过：值「{c}」已真实存在于个人事实（共 {len(facts)} 条）",
                    0.95,
                )
        preview = "、".join(values[:5]) if values else "（空）"
        return (
            "verified_failure",
            f"状态断言失败：目标值 {candidates[:3]} 未出现在真实个人事实中（现有：{preview}）",
            0.9,
        )

    return assertion
