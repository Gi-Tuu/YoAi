"""未打标签证据的模型分类（旁路异步补标签，2026-12-12）。

词典法（``evolution/fingerprint.py`` + ``evidence/tags.py``）判不出标签的长句
在历史数据里约占两成，它们不进任何能力桶，RSI 看板上就是一团「(无标签)」。
这类句子依赖语义而非关键词，词典补不动——这里在证据落盘后用主模型做一次
旁路分类：只对空标签证据触发、固定标签表、只收表内标签，后台异步执行、
失败静默（证据原样保留）。来源记 ``tag_sources[tag] = "model"``，可审计、
可被 rederive 的词典重算识别（只增不删，与 text/tool/inherited 同规则）。

标签表与词典同口径（``DEFAULT_TAG_LEXICON`` 的 8 个键），描述为人工定义的一行
含义；新增标签需两边同步（词典加键 + 这里加描述），差集在测试里守护。
"""

from __future__ import annotations

import re
from typing import Any

TAG_DESCRIPTIONS: dict[str, str] = {
    "writing": "撰写、润色、总结文本（文章、文案、摘要类产出）",
    "coding": "编写、调试或重构代码",
    "research": "联网检索、查资料、做调研核实",
    "planning": "制定计划、拆解步骤、安排后续事项",
    "memory": "记住或回忆用户的个人信息、偏好与约定",
    "temporal": "日期、时间、星期、时刻、时区相关",
    "files": "本地文件与目录的查看、读取或写入",
    "chat": "打招呼、闲聊等日常对话",
    "computer": "操作电脑桌面：截屏、看窗口、点击鼠标、敲键盘、切换应用",
    "modeling": "3D 建模：用 Blender/bpy 建模型、调材质灯光、渲染预览",
}

_TOKEN_RE = re.compile(r"[a-z][a-z_]*")
MAX_TAGS = 3


def taxonomy() -> tuple[str, ...]:
    return tuple(TAG_DESCRIPTIONS)


def build_messages(task_text: str) -> list[dict[str, str]]:
    options = "\n".join(f"- {tag}: {desc}" for tag, desc in TAG_DESCRIPTIONS.items())
    return [
        {"role": "system", "content": (
            "你是任务分类器。判断用户这句话主要属于哪类能力，只输出标签的英文名，"
            "逗号分隔，最多 2 个；都不属于就输出 none。不要解释。")},
        {"role": "user", "content": f"用户原话：{task_text}\n可选标签：\n{options}"},
    ]


def parse_tags(text: Any) -> list[str]:
    """从模型回复里只收表内标签（按出现顺序、去重、封顶）。

    回复格式不做严格假设：逗号/换行/空格分隔、带少量解释都容忍，
    表外词（含 none）一律丢弃——宁可补不到，不要标错进错桶。"""
    found: list[str] = []
    for token in _TOKEN_RE.findall(str(text or "").lower()):
        if token in TAG_DESCRIPTIONS and token not in found:
            found.append(token)
        if len(found) >= MAX_TAGS:
            break
    return found


def should_classify(evidence: Any) -> bool:
    """旁路触发条件：进化样本 + 无任何标签 + 还没被模型判过 + 原话非空。

    只判空标签的：词典/工具已能判的证据不重复花钱问模型；验证集样本
    （sample_class=validation）不进进化也不补，避免污染评测对照。"""
    if getattr(evidence, "sample_class", "evolution") != "evolution":
        return False
    if getattr(evidence, "fingerprint_tags", ()) :
        return False
    sources = getattr(evidence, "tag_sources", {}) or {}
    if "model" in sources.values():
        return False
    return bool(str(getattr(evidence, "task", "") or "").strip())


async def classify_tags(model: Any, task_text: str) -> list[str]:
    resp = await model.achat(build_messages(task_text), tools=None, tier="standard")
    return parse_tags(getattr(resp, "content", ""))
