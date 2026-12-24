"""从一轮对话中提取可沉淀的知识候选（确定性启发式，零模型调用）。

分级策略：
- 用户明确要求记住（"记住：…" / "帮我记一下…" / "remember …"）→ 高置信度，自动写入条目。
- 仅要求记住"刚才/这个结论"且无具体内容 → 从助手回复生成待确认候选（不自动写）。
- 普通对话中检测到约定 / 规范 / 决策 / 个人习惯表述 → 进待确认收件箱，由用户保留或丢弃。
- 其余闲聊、提问、临时任务不产生候选，避免噪音。

调用：`extract_candidates(user_text, assistant_text, scope=...)` 返回候选列表：
`{title, content, kind, tags, scope, source, reason, confidence, auto}`。
写入统一交给 `KnowledgeStore.capture()`（去重 + 收件箱 + 审计来源）。
"""

from __future__ import annotations

import re
from typing import Any

# 命令式前缀：位于句首或标点/空白之后，避免把"我记得这件事"误判成命令
_EXPLICIT_RE = re.compile(
    r"(?:^|[\s，,。；;！!])"
    r"(?:你)?(?:以后)?(?:要)?(?:请|帮我|麻烦)?"
    r"(?:记住|记一下|记下来|记到|记录一下|保存到|存入知识库|存到知识库|别忘了|不要忘了)"
    r"(?:到)?(?:项目记忆|知识库|记忆库|个人知识库)?"
    r"(?:一下)?"
    r"\s*[：:,，\-—]?\s*",
    re.IGNORECASE,
)
_EXPLICIT_EN_RE = re.compile(
    r"^\s*(?:please\s+)?remember(?:\s+that)?(?:\s*[:,\-]\s*|\s+)(.+)$",
    re.IGNORECASE | re.DOTALL,
)
# "记住这个 / 记住刚才的结论" 之类的指代，需要从上一轮助手回复补全
_REFERENCE_RE = re.compile(
    r"^(?:刚才|上面|前面|以上|这个|那个|这些|那些|它|这|结论|内容|回答|方案|要点|"
    r"刚才说的|刚才的结论|上面的结论|这个结论)[的之]?"
    r"(?:结论|内容|回答|方案|要点|东西|部分)?$"
)
_QUOTES = " \t\r\n\"'“”‘’「」『』《》【】`"
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*•·]|\d+[.、)]|[（(]\d+[)）])\s*")
_CHAT_FILLER_RE = re.compile(
    r"^(?:(?:那|嗯|行|好|对)[，,。！!\s:：]+|"
    r"(?:好的|好吧|行吧|嗯嗯|OK|ok|明白|明白了|收到)[，,。！!\s:：]+|"
    r"(?:那|嗯|行|好)(?=[以从每我决禁]))")
_QUESTION_NOISE_RE = re.compile(
    r"[？?]|(?:吗|呢|么)\s*$|怎么|如何|为什么|为何|是否|能不能|可不可以|有没有|要不要|"
    r"请问|哪个|哪些|多少", re.IGNORECASE)
_TEMPORARY_NOISE_RE = re.compile(
    r"今天|今晚|这次|本次|刚才|暂时|临时|先不|先这样|试试|随便|也许|可能|大概|"
    r"比如|例如|如果|假如|假设|听说|据说", re.IGNORECASE)
_REPORTED_NOISE_RE = re.compile(
    r"^(?:你|他|她|别人|有人|网上)(?:刚才|之前)?(?:说|提到|认为|建议)|"
    r"^(?:比如|例如|举个例子)")
_EMPTY_COMMIT_RE = re.compile(
    r"^(?:以后再说|以后再看|以后再聊|改天再说|之后再说|下次再说|以后别这样|"
    r"不要再这样|算了|随便|都行)$")

_STRONG_RULE_RE = re.compile(
    r"以后(?:都|统一|全部|一律|任何|所有)|之后都|今后都|从今天起|从今往后|"
    r"以后统一|统一用|统一使用|统一规范|一律用|一律使用|默认用|默认使用|"
    r"禁止使用|以后不要|以后别再|不要再这样|"
    r"约定[:：]|约定是|约定好|约定过|我们约定|按.{0,8}约定|"
    r"规范[:：]|规范是|原则是|标准是|"
    r"from now on|always use|never use|should always",
    re.IGNORECASE,
)
_DECISION_RE = re.compile(
    r"决定|敲定|定下来|最终方案|最终选|改为|改成|采用|选用|换成|不再用|"
    r"replaced by|decided to|we(?:'ll| will) use",
    re.IGNORECASE,
)
_PREFERENCE_RE = re.compile(
    r"我(?:习惯|偏好|通常|一般用|平时|喜欢用)|我一般|我平时",
    re.IGNORECASE,
)
_GOAL_RE = re.compile(r"目标是|计划是|打算在|里程碑|待办[:：]|todo[:：]", re.IGNORECASE)
_DECISION_KIND_RE = re.compile(r"决定|方案|最终|改为|改成|采用|选用|换成|decided|replaced", re.IGNORECASE)
_CONVENTION_KIND_RE = re.compile(
    r"以后|统一|一律|必须|禁止|不要|默认|约定|规范|标准|原则|always|never|from now|convention",
    re.IGNORECASE,
)
_FILE_KIND_RE = re.compile(r"(?:路径|文件|目录|脚本|仓库)(?:是|在|位于|[:：])", re.IGNORECASE)
_FACT_KIND_RE = re.compile(
    r"我是|我的|我叫|我住|专业|生日|习惯|偏好|喜欢|用户名|github|邮箱|学校|公司|常用|通常",
    re.IGNORECASE,
)
_TAG_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("发布", ("发布", "打包", "版本", "发版", "release")),
    ("前端", ("前端", "界面", "样式", "css", "react", "动效", "ui", "组件")),
    ("后端", ("后端", "python", "runtime", "接口", "api", "服务端", "脚本")),
    ("测试", ("测试", "pytest", "vitest", "回归", "用例")),
    ("知识库", ("知识库", "图谱", "记忆")),
    ("架构", ("架构", "模块", "重构", "拆分", "设计")),
    ("文档", ("文档", "readme", "教程", "说明")),
    ("安全", ("安全", "权限", "审批", "密钥", "注入")),
    ("模型", ("模型", "提示词", "prompt", "llm", "网关")),
    ("约定", ("约定", "规范", "统一", "一律")),
)
_DEFAULT_TAG_BY_KIND = {
    "decision": "决策", "convention": "约定", "goal": "目标",
    "file": "资料", "fact": "", "insight": "洞察", "note": "",
}


def _norm(text: Any) -> str:
    return re.sub(r"[\W_]+", "", str(text or "").lower(), flags=re.UNICODE)


def _clean_text(raw: Any) -> str:
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [_LIST_PREFIX_RE.sub("", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


def _strip_quotes(text: str) -> str:
    out = text.strip(_QUOTES)
    # 只剥掉最外层成对的引号
    pairs = (("“", "”"), ("「", "」"), ("『", "』"), ('"', '"'), ("'", "'"))
    for left, right in pairs:
        if len(out) >= 2 and out.startswith(left) and out.endswith(right):
            out = out[len(left):-len(right)].strip()
    return out.strip(_QUOTES)


def _infer_kind(content: str, *, explicit: bool = False) -> str:
    if _DECISION_KIND_RE.search(content):
        return "decision"
    if _CONVENTION_KIND_RE.search(content):
        return "convention"
    if _GOAL_RE.search(content):
        return "goal"
    if _FILE_KIND_RE.search(content):
        return "file"
    if _FACT_KIND_RE.search(content):
        return "fact"
    return "fact" if explicit and re.search(r"我|叫|是|为", content) else "note"


def _infer_tags(content: str, kind: str) -> list[str]:
    low = content.lower()
    tags: list[str] = []
    for tag, keywords in _TAG_RULES:
        if any(k in low for k in keywords) and tag not in tags:
            tags.append(tag)
    if not tags:
        default = _DEFAULT_TAG_BY_KIND.get(kind, "")
        if default:
            tags.append(default)
    return tags[:4]


def split_title_content(content: str) -> tuple[str, str]:
    """从一段自然语言里拆出便于图谱展示的短标题与正文。"""
    text = " ".join(str(content or "").split()).strip()
    text = _strip_quotes(text)
    if not text:
        return "", ""
    colon = re.match(r"^([^：:\n]{2,28})[：:]\s*(.+)$", text, re.DOTALL)
    if colon:
        left = colon.group(1).strip()
        right = colon.group(2).strip()
        if left and not re.match(r"^(?:记住|注意|备注|说明|要点|提示|问题)$", left) and len(right) >= 2:
            return left[:120], right
    statement = re.match(r"^(.{2,22}?)(?:是|为)(.{4,})$", text)
    if statement:
        left = statement.group(1).strip()
        right = statement.group(2).strip()
        if not re.search(r"如果|但是|因为|所以|以前|现在|不是|只是|还是|可是|于是|要是", left):
            return left[:120], right
    first = re.split(r"[。！!；;\n]", text)[0].strip(" ，,。;；：:")
    first = _strip_quotes(first)
    if first and len(first) <= 32:
        return first[:120], text
    return (text[:28].rstrip("，,。;；：:") + "…")[:120], text


def _candidate(text: str, *, scope: str, kind: str, source: str, reason: str,
               confidence: float, auto: bool, explicit: bool = False) -> dict[str, Any] | None:
    body = _clean_text(_strip_quotes(text))
    if len(body) < 4:
        return None
    title, content = split_title_content(body)
    if not title or not content:
        return None
    kind = kind or _infer_kind(content, explicit=explicit)
    return {
        "title": title[:120],
        "content": str(content)[:2000],
        "kind": kind,
        "tags": _infer_tags(f"{title}\n{content}", kind),
        "scope": scope or "global",
        "source": source,
        "reason": reason,
        "confidence": round(float(confidence), 2),
        "auto": bool(auto),
    }


def _explicit_candidate(text: str, assistant_text: str, scope: str) -> dict[str, Any] | None:
    m = _EXPLICIT_EN_RE.match(text)
    if m:
        body = m.group(1).strip()
    else:
        m = _EXPLICIT_RE.search(text)
        if not m:
            return None
        body = text[m.end():].strip()
    body = _strip_quotes(body)
    body = body.lstrip("：:,，-— ").strip()
    # "记住这个 / 记住刚才的结论"：没有具体内容，用上一轮助手回复生成待确认候选
    ref_body = body.strip("。.！!？? ")
    if not body or _REFERENCE_RE.match(ref_body):
        summary = _clean_text(assistant_text)
        if len(summary) < 12:
            return None
        clipped = summary[:600].rstrip()
        title, content = split_title_content(clipped)
        if not title or len(content) < 8:
            return None
        kind = _infer_kind(content)
        return {
            "title": title[:120], "content": content[:2000], "kind": kind,
            "tags": _infer_tags(f"{title}\n{content}", kind),
            "scope": scope, "source": "assistant-summary",
            "reason": "用户要求记住上一轮内容，已生成待确认候选",
            "confidence": 0.62, "auto": False,
        }
    if _looks_sensitive_secret(body):
        return None  # 密码/密钥/令牌绝不写入自动知识候选
    kind = _infer_kind(body, explicit=True)
    return _candidate(body, scope=scope, kind=kind, source="auto-explicit",
                      reason="用户明确要求记住", confidence=0.95, auto=True, explicit=True)


_SENSITIVE_SECRET_RE = re.compile(
    r"(密码|口令|api[_\s-]?key|access[_\s-]?token|refresh[_\s-]?token|secret|私钥|密钥)"
    r"\s*[:：是为=]?\s*[A-Za-z0-9_\-@#*]{4,}",
    re.IGNORECASE,
)
_SK_TOKEN_RE = re.compile(r"\b(sk-[A-Za-z0-9]{14,}|ghp_[A-Za-z0-9]{14,}|xox[baprs]-[A-Za-z0-9-]{12,})\b")


def _looks_sensitive_secret(text: str) -> bool:
    s = str(text or "")
    return bool(_SENSITIVE_SECRET_RE.search(s) or _SK_TOKEN_RE.search(s))


def _segments(text: str) -> list[str]:
    out: list[str] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.endswith(("？", "?")):
            continue
        for part in re.split(r"[。！!；;]+", line):
            for seg in re.split(r"(?<=[.!?])\s+", part):
                seg = _LIST_PREFIX_RE.sub("", seg).strip()
                if not seg or seg.endswith(("？", "?")) or "？" in seg:
                    continue
                out.append(seg)
    return out


def extract_candidates(user_text: str, assistant_text: str = "", *,
                       scope: str = "global") -> list[dict[str, Any]]:
    """从用户发言（与可选助手回复）提取知识候选；最多返回 3 条。"""
    text = str(user_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or text.startswith("/"):
        return []
    scope = str(scope or "global").strip() or "global"

    # 明确命令优先：命中后不再走启发式，避免把命令句拆成别的候选
    explicit_match = _EXPLICIT_EN_RE.match(text) is not None or _EXPLICIT_RE.search(text) is not None
    if explicit_match:
        item = _explicit_candidate(text, str(assistant_text or ""), scope)
        return [item] if item else []

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for seg in _segments(text):
        seg = _CHAT_FILLER_RE.sub("", seg).strip()
        if len(seg) < 6 or len(seg) > 320:
            continue
        if _EXPLICIT_RE.search(seg):
            continue
        if (_QUESTION_NOISE_RE.search(seg) or _TEMPORARY_NOISE_RE.search(seg)
                or _REPORTED_NOISE_RE.search(seg) or _EMPTY_COMMIT_RE.match(seg)):
            continue
        marker: tuple[str, str, float] | None = None
        if _STRONG_RULE_RE.search(seg):
            marker = ("convention", "检测到约定 / 规范类表述", 0.78)
        elif _DECISION_RE.search(seg):
            marker = ("decision", "检测到决策类表述", 0.74)
        elif _PREFERENCE_RE.search(seg):
            marker = ("fact", "检测到个人偏好表述", 0.64)
        elif _GOAL_RE.search(seg):
            marker = ("goal", "检测到目标 / 待办表述", 0.66)
        if marker is None:
            continue
        kind, reason, confidence = marker
        item = _candidate(seg, scope=scope, kind=kind, source="rule-heuristic",
                          reason=reason, confidence=confidence, auto=False)
        if item is None:
            continue
        key = (scope, _norm(item["title"]), _norm(item["content"]))
        if key in seen:
            continue
        seen.add(key)
        candidates.append(item)
        if len(candidates) >= 3:
            break
    return candidates