"""过渡语/空头行动承诺检测 — 主对话模型的"假行动"防护。

模型偶尔只说"我要去做 / 我重试一下"而不真的调工具，Core 会把这句当最终答案
（纯文本 = 结束），用户看到"他说去查但没结果"（2026-11-24 真实生产问题，
最初在 GatewayModelProvider 内实现；提取到本模块供多个 Provider 复用；
2026-12-24 扩展覆盖带上下文的长句末尾承诺）。
"""
from __future__ import annotations

import re

# 保留原有整段短过渡语正则（公开导出，兼容既有调用与测试）。
STALL_RE = re.compile(
    r"^\s*(好的|行|嗯|收到|明白|ok)?[，,。\s]*"
    r"(我(去|来|马上|这就|现在|先)?"
    r"(查|看|试|找|确认|检查|调用|执行|弄|办|处理|看看|查查|试试|找找|试试看)"
    r"(一下|一查|看|吧|咯|嘛)?|"
    r"让(我|俺)(看看|查查|试试|找找)|稍等|等一下|请稍候)"
    r"[。！!~\s…]*$",
    re.IGNORECASE,
)
STALL_NUDGE = "请直接调用工具执行，不要只描述你要做什么，然后给出最终结果。"

# 句尾第一人称即时行动承诺（允许带上下文，如“别哭，刚才是维护……我重试一下。”）。
_PROMISE_END_RE = re.compile(
    r"^(?:(?:我|让我|我来|我们|那我们)(?:马上|现在|这就|立刻|先|重新|再|接着|继续)?"
    r"|(?:马上|这就|立刻|现在|重新|再|接着|继续|稍等)[，,]?\s*(?:我)?)"
    r"(?:重试|再试|试一下|试一试|再试一次|重试一次|重跑一次|再跑一次|重新跑|重新查|再查|再搜|再找"
    r"|查|查一下|搜索|搜一下|找|找一下|看|看一下|跑|跑一下|运行|执行|打开|检查|确认|处理|跟进|改|改一下|验证)"
    r"(?:一下|一次|一遍|看看)?"
    r"[吧呀啊啦哦嘛～~….\s]*$",
    re.IGNORECASE,
)
_EN_PROMISE_END_RE = re.compile(
    r"(?:let me|i'?ll|i will)\s+(?:retry|try again|check|search|look into|run|open|inspect|verify)\b.*[.!~]?$",
    re.IGNORECASE,
)
# 给用户的建议、条件句、反问句不算模型承诺立即执行。
_NON_COMMITMENT_HINTS = (
    "如果", "要是", "若 ", "你可以", "您可以", "建议", "要不要", "需要我", "是否需要",
    "能否", "能不能", "可不可以", "吗", "呢", "请", "自行", "供你", "供您",
)
_DONE_HINTS = (
    "已重试", "已经重试", "已查", "已经查", "已经检查", "已检查", "已完成", "已经执行",
)

# 创作/娱乐/陪伴类上下文：末尾若只是「我来讲/我唱/稍等」类过场话，不应误判为「必须调工具」。
_GENERATIVE_CONTEXT_HINTS = (
    "我唱", "唱给你", "给你唱", "讲故事", "讲个故事", "讲个笑话", "写首诗", "写一首歌",
    "编个故事", "来段相声", "说段", "陪你聊", "安慰你", "角色扮演", "扮演一下", "给你讲",
)
_TOOL_ACTION_WORDS = re.compile(r"查|搜|检索|重试|重跑|运行|执行|调工具|调用工具|grep|shell")
_CREATIVE_USER_RE = re.compile(
    r"(唱|首歌|歌词|故事|笑话|写诗|写首|编个|相声|角色扮演|扮演|安慰|陪聊|夸我|哄我|画画|画一)"
)


def _is_commitment_sentence(sentence: str) -> bool:
    s = str(sentence or "").strip()
    if not s or len(s) > 80:
        return False
    if any(h in s for h in _NON_COMMITMENT_HINTS) or any(d in s for d in _DONE_HINTS):
        return False
    return bool(_PROMISE_END_RE.match(s) or _EN_PROMISE_END_RE.search(s))


def is_stall_text(text: str) -> bool:
    """判断输出是否为「只承诺行动、没有实际结果」的过渡语（含带宾语的短行动承诺）。"""
    value = str(text or "").strip()
    if not value:
        return False
    if STALL_RE.match(value):
        # 纯生成场景里单独的「稍等/让我看看」可能只是开场白，不进工具强纠偏
        if any(h in value for h in _GENERATIVE_CONTEXT_HINTS) and not _TOOL_ACTION_WORDS.search(value):
            return False
        return True
    # 带宾语的即时行动过渡语：「我先查一下您之前记录的房东账号」「我去打开那个配置文件看看」。
    # 整句 ≤45 字、非问句/建议/条件句、无完成态字样，且是明确的第一人称立即执行语气。
    if len(value) <= 45 and not any(h in value for h in _NON_COMMITMENT_HINTS + ("请问", "告诉", "你想", "哪一", "哪个")):
        m = re.match(
            r"^(?:好的|行|嗯|收到|明白)?[，,。\s]*"
            r"(?:我(?:先|去|来|马上|这就|现在)?|让我)\s*"
            r"(?:查|看|试|确认|检查|打开|运行|执行|搜索|搜|找|重试|再查|重新查)"
            r"(?:一下|一次|看|试)?"
            r"[：:，,\s]*[^。！!？!?\n]{0,22}[。！!~…\s]*$",
            value,
        )
        if m and not any(d in value for d in _DONE_HINTS):
            if not (any(h in value for h in _GENERATIVE_CONTEXT_HINTS) and not _TOOL_ACTION_WORDS.search(value)):
                return True
    # 按逗号/句号也切分：支持“刚才失败了，我马上再跑一次。”取最后短分句。
    clauses = [p.strip() for p in re.split(r"[，,。；;：:！？!?\n]+", value) if p.strip()]
    if not clauses:
        return False
    tail = clauses[-2:] if len(clauses[-1]) <= 3 and not _is_commitment_sentence(clauses[-1]) else clauses[-1:]
    hit = any(_is_commitment_sentence(p) for p in tail)
    if hit and any(h in value for h in _GENERATIVE_CONTEXT_HINTS) and not _TOOL_ACTION_WORDS.search(tail[-1]):
        return False
    return hit


def is_creative_user_request(user_text: str) -> bool:
    """用户本轮明确要求唱歌/讲故事/写诗/扮演等纯生成内容时，不硬逼模型调工具。"""
    s = str(user_text or "")
    if not s or _TOOL_ACTION_WORDS.search(s):
        return False
    return bool(_CREATIVE_USER_RE.search(s))


def action_promise_prompt(text: str) -> str:
    """runtime 行动护栏追问：要求把上一轮承诺落成工具收据，或明确说出阻塞。"""
    excerpt = " ".join(str(text or "").split())[:180]
    return (
        "系统检测到你在上一轮回复里承诺了要继续/重试某个操作，但系统没有任何新的工具执行记录，"
        "所以这次操作实际上并没有发生。\n"
        f"你刚才的原话摘录：「{excerpt}」\n"
        "请直接调用工具执行：先从对话上下文确认你承诺要重试或执行的具体操作，"
        "能执行的现在立刻调工具真正完成，并依据工具返回的真实结果回复；"
        "如果你无法确定用户要重试哪一项、缺少必要参数或权限，"
        "请直接说明需要用户确认/提供什么，不要再用“我重试一下”“马上处理”之类的承诺收尾。"
    )


def honest_stall_text(text: str) -> str:
    """追问后仍只说不做时的兜底文案：绝不把未执行的重试承诺当最终答复。"""
    value = str(text or "").strip()
    note = "（系统核实：这一轮仍未实际发起工具调用，上述重试/后续操作并未执行。）"
    if value:
        return value + "\n\n" + note
    return "这一轮我只给出了重试说明，但没有实际发起工具调用，因此操作尚未执行。你可以说明要重试的具体项目或回复“继续”。"
