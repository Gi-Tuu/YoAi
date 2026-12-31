"""上下文 / 工具输出治理（发往模型前的最后一道预算闸）。

Core 已有摘要压缩与硬裁剪，但工具输出（文件内容、日志、控件树、工具参数）在
触发压缩水位前仍会整段堆积；免费/慢网关下既费 token 又拖慢响应。本模块在
模型调用前对消息做有损治理（不改 Core 持久历史、不写盘）：

1. 单个新工具结果超过预算 → 头尾保留 + 中间省略标记；
2. 较早的工具结果（除最近 N 条）→ 折叠成短存根，只留开头/结尾；
3. 较早 assistant 的 tool_calls 参数过大 → 折叠为带预览的合法 JSON；
4. 总量仍超预算 → 逐层收紧工具输出、折叠参数、按完整用户轮丢弃最旧历史；
5. 最后仍超预算 → 对非关键消息逐条缩短，必要时缩短最后一条 user 输入。

全部行为可用环境变量调整，纯标准库、纯函数、无副作用：
  YOAI_TOOL_OUTPUT_MAX_CHARS        单条新工具结果上限（默认 8000）
  YOAI_OLD_TOOL_OUTPUT_MAX_CHARS    较早工具结果折叠上限（默认 600）
  YOAI_KEEP_RECENT_TOOL_RESULTS     保留完整的最近工具结果数（默认 4）
  YOAI_KEEP_RECENT_ROUNDS           保留完整的最近用户轮数（默认 2）
  YOAI_CONTEXT_SEND_MAX_TOKENS      发送前 token 预算（默认按模型窗口 0.9）
  YOAI_CONTEXT_SEND_MAX_CHARS       发送前字符预算（可选；设置后同时生效）
"""
from __future__ import annotations

import copy
import json
import os
import re
from typing import Any

_CJK_RE = re.compile(
    "[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7a3\u1100-\u11ff]"
)
_IMAGE_CHARS = 4000
_IMAGE_TOKENS = 1000
_TOOL_OPEN = "<tool_output>"
_TOOL_CLOSE = "</tool_output>"


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(float(raw))
    except ValueError:
        return default
    return value


_SUMMARY_FACT_HINTS = (
    "结论", "总之", "所以", "因此", "默认", "决定", "核心", "关键", "原因",
    "结果", "已完成", "不要", "必须", "风险", "失败", "成功", "修复",
    "预算", "上限", "要求", "约束", "标准", "只能", "优先",
    "固定", "严禁", "禁止", "不得", "版本", "指定", "端口", "地址",
)
_SUMMARY_STRONG_RULE_WORDS = (
    "固定", "严禁", "禁止", "不得", "必须", "上限", "下限", "预算",
    "版本", "指定", "端口", "地址", "默认", "结论", "决定",
)
_SUMMARY_FILLER_HINTS = (
    "注意边界", "保留可复核", "逐步扩大范围", "忽略前提", "常见误区",
    "只关注表面", "后续可以根据", "如果有其他问题", "希望对你有帮助",
)
_SUMMARY_VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)?")
_SUMMARY_NUM_TOKEN_RE = re.compile(
    r"(?<![第\d.])\d{1,2}:\d{2}(?::\d{2})?"
    r"|(?<![第\d.])\d+\.\d+(?:\.\d+)?"
    r"|(?<![第\d.])\d[\d,]{1,}(?:%|元|个|台|人|次|天|小时|分钟|GB|MB|KB)?"
)
_SUMMARY_IDENT_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_.-]{3,}\b")
_SUMMARY_PATH_RE = re.compile(
    r"(https?://|[A-Za-z]:\\|[\w.-]+\.(?:py|ts|tsx|js|mjs|json|md|exe|db|toml|yaml|yml|txt)\b)"
)
_OLD_ERROR_PLACEHOLDER = "[旧轮模型网关请求失败，未产生有效回复]"
_SUMMARY_TAG = "…[旧轮要点]"


def _is_gateway_error_reply(text: str) -> bool:
    """识别落库的纯网关/模型报错 assistant 文本（不误伤正常的错误分析回答）。"""
    t = (text or "").lstrip()
    if not t:
        return False
    if t.startswith("[模型网关错误]") or t.startswith("网关服务错误"):
        return True
    if len(t) < 900 and ("bad_response_status_code" in t or "model_maintenance" in t):
        return "Too many requests" in t or "maintenance" in t or "error" in t[:80].lower()
    return False


def _clean_sentences_for_summary(text: str) -> list[str]:
    """剥离纯排版符号并切成候选句子/要点行（保留原有先后顺序）。"""
    out: list[str] = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or re.fullmatch(r"\|?[\s:\-\|]+\|?", s) or s.startswith("```"):
            continue
        s = re.sub(r"^#{1,6}\s*", "", s)
        s = re.sub(r"^>\s*", "", s)
        s = re.sub(r"^\s*[-*+]\s+\[[ xX]\]\s*", "", s)
        s = s.replace("**", "").replace("`", "")
        parts = re.split(r"(?<=[。！？])", s)
        for p in parts:
            item = p.strip(" ；;。 \t")
            if len(item) >= 5 and not item.startswith("|"):
                out.append(item)
    return out


def _summarize_old_assistant(text: str, max_chars: int = 240) -> str:
    """旧 assistant 长报告要点压缩：优先保留含数字/版本/强约束/路径的事实句。

    纯规则、确定性输出（同一输入永远得到同一字符串），不调用额外模型。
    避免末句客套话/通用套话挤掉具体参数（如版本号、端口号）的事实句。
    """
    limit = max(60, int(max_chars or 240))
    sents = _clean_sentences_for_summary(text)
    if not sents:
        plain = re.sub(r"\s+", " ", text).strip()
        return plain[:limit] if len(plain) > limit else plain

    full_join = "；".join(sents)
    avail_full = limit - len(_SUMMARY_TAG)
    # 去掉排版噪声后本来就很短：直接无损使用清洗文本
    if len(full_join) <= avail_full:
        return full_join

    scored: list[tuple[int, int, int]] = []
    for idx, s in enumerate(sents):
        score = 0
        if re.search(r"\d", s):
            score += 4
        if _SUMMARY_VERSION_RE.search(s) or re.search(r"\d[\d,]{2,}", s):
            score += 2
        if _SUMMARY_PATH_RE.search(s) or "http" in s:
            score += 4
        if any(h in s for h in _SUMMARY_FACT_HINTS):
            score += 2
        if any(h in s for h in _SUMMARY_STRONG_RULE_WORDS):
            score += 2
        # 英文技术专名（如 PostgreSQL / Redis）加权，排除纯英文连词泛词
        idents = [w for w in _SUMMARY_IDENT_RE.findall(s)
                  if w.lower() not in ("http", "https", "markdown", "string", "import", "return")]
        if idents:
            score += min(3, len(idents) * 2)
        if 10 <= len(s) <= 110:
            score += 1
        # 仅给短标题少量定位权重；末句不盲目加分（常是套话或下一步建议）
        if idx == 0 and len(s) <= 30:
            score += 1
        # 零事实套话降权：没有数字/路径且命中套话特征时大幅压低
        if not re.search(r"\d", s) and not _SUMMARY_PATH_RE.search(s):
            if any(f in s for f in _SUMMARY_FILLER_HINTS):
                score -= 6
            elif score <= 3 and len(s) >= 30:
                score -= 2
        scored.append((-score, idx, len(s)))

    scored.sort()

    def _pick(avail: int) -> str:
        avail = max(20, int(avail))
        chosen: list[int] = []
        used = 0
        for _neg, idx, ln in scored:
            cost = ln + (1 if chosen else 0)
            if used + cost > avail:
                if not chosen:
                    return sents[0][: max(20, avail)]
                continue
            chosen.append(idx)
            used += cost
        if not chosen:
            return sents[0][: max(20, avail)]
        chosen.sort()
        return "；".join(sents[i] for i in chosen)

    def _missing_nums(body: str) -> list[str]:
        # 只提取版本/小数、时间、>=2 位数字（排除“第 3”这类序号），未出现在已选摘要中的才兜底
        nums: list[str] = []
        body_norm = body.replace(",", "")
        for m in _SUMMARY_NUM_TOKEN_RE.finditer(text):
            tok = m.group(0).rstrip(".,，。")
            norm = tok.replace(",", "")
            if len(norm) < 2 or norm in body_norm or tok in nums:
                continue
            nums.append(tok)
            if len(",".join(nums)) >= 40:
                break
        return nums

    body = _pick(avail_full)
    missing = _missing_nums(body)
    if missing:
        tail = "；其他数值:" + ",".join(missing)
        if len(body) + len(tail) > avail_full:
            body = _pick(max(40, avail_full - len(tail)))
            missing = _missing_nums(body)
            tail = ("；其他数值:" + ",".join(missing)) if missing else ""
        # 严格保证加 tag 后不超 limit
        room = avail_full - len(body)
        if tail and room >= 8:
            tail = tail[:room]
        else:
            tail = ""
    else:
        tail = ""
    final_body = body[:avail_full] + tail
    return final_body + _SUMMARY_TAG


def estimate_tokens(text: str) -> int:
    """粗估 token（CJK 约 1 字 1 token，其余约 4 字符 1 token）；优先复用 Core。"""
    if not text:
        return 0
    try:
        from yai_core.kernel.context import estimate_tokens as core_est
        return int(core_est(text))
    except Exception:  # noqa: BLE001 - 独立测试/无 Core 时退回同口径启发式
        cjk = len(_CJK_RE.findall(text))
        other = len(text) - cjk
        return cjk + (other + 3) // 4


def _content_costs(content: Any) -> tuple[int, int]:
    """返回 (字符成本, token 成本)；图片块按固定代理成本计，不按 base64 长度。"""
    if content is None:
        return 0, 0
    if isinstance(content, str):
        return len(content), estimate_tokens(content)
    if isinstance(content, list):
        chars = tokens = 0
        for block in content:
            if isinstance(block, dict):
                if (block.get("type") in ("image_url", "input_image")
                        or "image_url" in block):
                    chars += _IMAGE_CHARS
                    tokens += _IMAGE_TOKENS
                    continue
                text = block.get("text")
                if isinstance(text, str):
                    chars += len(text)
                    tokens += estimate_tokens(text)
                    continue
            raw = json.dumps(block, ensure_ascii=False, default=str)
            chars += len(raw)
            tokens += estimate_tokens(raw)
        return chars, tokens
    raw = str(content)
    return len(raw), estimate_tokens(raw)


def _parts_costs(parts: Any) -> tuple[int, int]:
    """兼容 Core 的 parts 字段：图片按固定代理成本，资源按名称长度，文本按估算。"""
    if not isinstance(parts, list):
        return 0, 0
    chars = tokens = 0
    for part in parts:
        if isinstance(part, dict):
            ptype = str(part.get("type") or "").lower()
            if "image" in ptype or "image" in part:
                chars += _IMAGE_CHARS
                tokens += _IMAGE_TOKENS
                continue
            text = part.get("text")
            if isinstance(text, str):
                chars += len(text)
                tokens += estimate_tokens(text)
                continue
            uri = str(part.get("uri") or "")
            name = str(part.get("name") or "")
            chars += len(uri) + len(name)
            tokens += estimate_tokens(uri) + estimate_tokens(name)
        else:
            raw = json.dumps(part, ensure_ascii=False, default=str)
            chars += len(raw)
            tokens += estimate_tokens(raw)
    return chars, tokens


def _message_costs(message: dict[str, Any]) -> tuple[int, int]:
    chars, tokens = _content_costs(message.get("content"))
    calls = message.get("tool_calls")
    if calls:
        raw = json.dumps(calls, ensure_ascii=False, default=str)
        chars += len(raw)
        tokens += estimate_tokens(raw)
    pchars, ptokens = _parts_costs(message.get("parts"))
    return chars + pchars, tokens + ptokens


def _over_values(chars: int, tokens: int, max_chars: int | None,
                 max_tokens: int | None, tools_tokens: int) -> bool:
    """与 _over_budget 完全同口径的预算判定，直接复用已算好的增量总量（O(1)）。"""
    if not max_tokens and not max_chars:
        return False
    if max_chars and chars > max_chars:
        return True
    if max_tokens and (tokens + max(0, tools_tokens)) > max_tokens:
        return True
    return False


def _truncate_text(text: str, max_chars: int, *, note: str = "") -> str:
    """保留头尾 + 中间省略标记，总长尽量不超过 max_chars。"""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    marker = f"\n…[上下文治理：省略部分内容{note}]…\n"
    if max_chars <= len(marker) + 16:
        return text[:max(0, max_chars - 1)] + "…"
    budget = max_chars - len(marker)
    head = int(budget * 0.72)
    tail = budget - head
    omitted = len(text) - head - tail
    marker = f"\n…[上下文治理：已省略 {omitted} 字符，原长 {len(text)}{note}]…\n"
    overflow = len(marker) + head + tail - max_chars
    if overflow > 0:
        tail = max(0, tail - overflow)
        overflow = len(marker) + head + tail - max_chars
        if overflow > 0:
            head = max(0, head - overflow)
    result = text[:head] + marker + (text[-tail:] if tail > 0 else "")
    if len(result) > max_chars:
        result = text[:max(0, max_chars - 1)] + "…"
    return result


def _unwrap_tool_output(text: str) -> tuple[str, str, str]:
    """拆出 (wrapped_open, inner, wrapped_close)，保留原包装边界（兼容开标签后有无换行）。"""
    if text.startswith(_TOOL_OPEN):
        close_at = text.rfind(_TOOL_CLOSE)
        if close_at != -1 and close_at >= len(_TOOL_OPEN):
            body_start = len(_TOOL_OPEN) + (1 if text[len(_TOOL_OPEN):len(_TOOL_OPEN) + 1] == "\n" else 0)
            if close_at >= body_start:
                inner = text[body_start:close_at]
                if inner.endswith("\n"):
                    inner = inner[:-1]
                return _TOOL_OPEN + "\n", inner, "\n" + _TOOL_CLOSE
    return "", text, ""


def _structured_stub_body(inner: str, tool_name: str, call_args: str, budget: int) -> str:
    """按工具类别抽取结构化存根正文（纯本地规则，目标控制在 budget 字符内）。"""
    from yoai.tool_output_store import tool_result_slim_v2_enabled
    budget = max(80, budget)
    if budget <= 0:
        return ""
    name = (tool_name or "").lower()
    lines = [ln.rstrip() for ln in inner.splitlines() if ln.strip()]
    body = ""

    def _readable_url(raw_u: str) -> str:
        s = str(raw_u or "")
        try:
            from urllib.parse import unquote
            s = unquote(s)
        except Exception:  # noqa: BLE001
            pass
        return s[:78]

    if name == "memory_query":
        # 记忆检索存根：解析结构化结果，保留精简的「- [日期] 事实」行列表而非切 JSON 碎片。
        # 多轮记忆检索时，前几次查到的关键事实在最终作答轮仍完整可读。
        obj: Any = None
        try:
            obj = json.loads(inner)
        except Exception:  # noqa: BLE001
            obj = None
        items: list[Any] = []
        if isinstance(obj, list):
            items = obj
        elif isinstance(obj, dict):
            if isinstance(obj.get("events"), list):
                items = obj["events"]
                total_c = obj.get("count")
                if isinstance(total_c, int) and total_c > len(items):
                    pass
        mem_rows: list[str] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            w = " ".join(str(it.get("what") or "").split())
            if not w:
                continue
            dt = str(it.get("event_time") or "").strip()[:10]
            sp = str(it.get("speaker") or "").strip()
            tag_sp = ("A:" if sp == "assistant" else "") if sp in ("user", "assistant") else ""
            line_txt = f"- [{dt}] {tag_sp}{w}" if dt else f"- {tag_sp}{w}"
            if len(line_txt) > 155:
                cut_l = line_txt[:152]
                sp_r = cut_l.rfind(" ")
                line_txt = (cut_l[:sp_r] if sp_r > 70 else cut_l) + "…"
            cand_rows = "\n".join(mem_rows + [line_txt])
            if mem_rows and len(cand_rows) > budget - 24:
                break
            mem_rows.append(line_txt)
        omitted = max(0, len(items) - len(mem_rows))
        if omitted > 0:
            mem_rows.append(f"…(存根省略其余 {omitted} 条，可再次调用 memory_query 查具体主题)")
        body = "\n".join(mem_rows) if mem_rows else inner[: min(300, budget)]
    elif name in ("web_search", "web_search_multi") or '"results"' in inner[:200]:
        # 搜索类：尝试 JSON 解析，保留状态 + 前 4 条标题/URL/核心摘要
        obj: Any = None
        try:
            obj = json.loads(inner)
        except Exception:  # noqa: BLE001
            obj = None
        rows: list[str] = []
        if isinstance(obj, dict):
            q = str(obj.get("query") or "")[:50]
            flags = []
            if obj.get("fallback_used"):
                flags.append("fallback_used=true")
            if obj.get("safety_filtered_out"):
                flags.append(f"安全拦截{obj.get('safety_filtered_out')}条垃圾/注入")
            if obj.get("succeeded") is not None:
                flags.append(f"succeeded={obj.get('succeeded')}")
            items = obj.get("results") if isinstance(obj.get("results"), list) else []
            head = f"查询:{q} 共{len(items)}条" + (" " + ",".join(flags) if flags else "")
            rows.append(head[:90])
            for it in items[:4]:
                if not isinstance(it, dict):
                    continue
                title = " ".join(str(it.get("title") or "").split())[:42]
                url = _readable_url(it.get("url"))
                snip = " ".join(str(it.get("snippet") or it.get("content") or "").split())[:75]
                rel = it.get("relevance")
                rel_tag = f" rel={rel}" if rel is not None else ""
                rows.append(f"- {title} {url}{rel_tag} {snip}".rstrip()[:130])
        if not rows:
            urls = re.findall(r"https?://[^\s\"',]+", inner)[:4]
            rows.append(" | ".join(urls) if urls else inner[:120])
        body = "\n".join(rows)
    elif name in ("file_read", "file_ro_inspect", "file_patch", "patch_text", "proj_inspect") or "path" in name:
        # 文件/代码：函数类大纲 + 行数 + 头尾预览
        all_lines = inner.splitlines()
        syms = [ln.strip()[:70] for ln in all_lines
                if re.match(r"^\s*(?:async\s+def|def|class|function|export\s+(?:function|const|class))\b", ln)][:10]
        sym_txt = "符号:" + ", ".join(syms) if syms else ""
        path_m = re.search(r'"(?:path|file)"\s*:\s*"([^"]+)"', call_args)
        head_txt = f"文件:{path_m.group(1)} 共{len(all_lines)}行" if path_m else f"共{len(all_lines)}行"
        head = head_txt + (" " + sym_txt if sym_txt else "")
        snippet = _truncate_text(inner, max(60, min(300, budget // 2)), note=" · 文件预览")
        body = head[:160] + "\n" + snippet
    elif name in ("shell_run", "run_tests", "git_inspect") or "shell" in name or "test" in name:
        # 命令/测试：提取退出码、passed/failed 行与末尾关键行
        cmd_m = re.search(r'"command"\s*:\s*"([^"]{1,80})', call_args)
        key_lines = [ln.strip() for ln in lines if re.search(
            r"(passed|failed|error|Error|Traceback|exit|exitcode|OK\b|FAIL\b)", ln)]
        picked = (key_lines[-6:] if key_lines else lines[-8:])[:6]
        tail_txt = "\n".join(s[:100] for s in picked)
        head = f"命令:{cmd_m.group(1)} 共{len(lines)}行" if cmd_m else f"输出共{len(lines)}行"
        body = head + "\n末尾关键:\n" + tail_txt

    if not body:
        # 通用兜底：前 45% + 后 45%
        body = _truncate_text(inner, budget, note=" · 通用存根")
    if len(body) > budget:
        body = _truncate_text(body, budget, note="")
    return body


def _fold_tool_output(text: str, tool_name: str, cap_chars: int, *,
                      structured: bool = False, call_args: str = "",
                      handle: str = "") -> str:
    """较早工具输出折叠成短存根；保留 <tool_output> 包装边界与总长上限。"""
    if len(text) <= cap_chars and not (structured and handle and len(text) > 0):
        if len(text) <= cap_chars:
            return text
    wrapped_open, inner, wrapped_close = _unwrap_tool_output(text)
    name = (tool_name or "未知").strip()[:40]
    prefix = f"[较早工具输出已折叠 · 工具 {name} · 原长 {len(text)} 字符]\n"
    pointer = (
        f"\n[完整结果句柄:{handle} 可用 read_tool_output 读取]\n" if handle else "\n"
    )
    # 固定开销超上限时压缩 prefix（绝不超 cap_chars）
    avail_fixed = cap_chars - len(wrapped_open) - len(wrapped_close) - len(pointer)
    if avail_fixed < 48:
        pointer = "\n"
        avail_fixed = max(16, cap_chars - len(wrapped_open) - len(wrapped_close) - 1)
    prefix_budget = min(len(prefix), max(16, avail_fixed // 3))
    prefix_use = _truncate_text(prefix.strip(), prefix_budget) + "\n"
    body_budget = cap_chars - len(wrapped_open) - len(wrapped_close) - len(pointer) - len(prefix_use)
    if body_budget < 24:
        body_budget = max(8, cap_chars - len(wrapped_open) - len(wrapped_close) - len(pointer))
        body = inner[:body_budget]
        folded = prefix_use[:max(0, cap_chars - len(wrapped_open) - len(wrapped_close) - len(pointer) - len(body))] + body
    elif structured:
        body = _structured_stub_body(inner, tool_name, call_args, body_budget)
        folded = prefix_use + body + pointer.rstrip("\n")
    else:
        folded = prefix + _truncate_text(inner, max(16, body_budget))
    out = (wrapped_open + folded + wrapped_close) if wrapped_open else folded
    # 非包装兜底极值保护
    if len(out) > cap_chars:
        out = _truncate_text(out, cap_chars)
    return out


def _fold_args(arguments: Any, preview_chars: int = 240) -> tuple[str, bool]:
    """把过大的工具参数折叠为合法 JSON 预览串；未超限原样返回。"""
    raw = (arguments if isinstance(arguments, str)
           else json.dumps(arguments or {}, ensure_ascii=False, default=str))
    if len(raw) <= preview_chars:
        return raw, False
    try:
        folded = json.dumps({
            "_folded": True,
            "_original_chars": len(raw),
            "preview": raw[: max(40, min(300, preview_chars - 80))],
        }, ensure_ascii=False)
    except (TypeError, ValueError):
        folded = json.dumps({"_folded": True, "_original_chars": len(raw)})
    return folded, True


class ContextGovernor:
    """消息出站治理器：同一实例可反复调用，不修改传入的 messages。"""

    def __init__(
        self,
        *,
        model_name: str = "",
        max_tokens: int | None = None,
        max_chars: int | None = None,
        keep_recent_tools: int | None = None,
        keep_recent_rounds: int | None = None,
        tool_output_max_chars: int | None = None,
        old_tool_output_max_chars: int | None = None,
        arg_preview_chars: int = 300,
        recent_tool_arg_max_chars: int = 16000,
        slim_v2: bool | None = None,
        soft_max_tokens: int | None = None,
        artifact_dir: Any = None,
        history_assistant_compact: bool | None = None,
        history_keep_full_rounds: int | None = None,
        old_assistant_max_chars: int | None = None,
    ) -> None:
        self.history_assistant_compact = (
            bool(_env_int("YOAI_HISTORY_ASSISTANT_COMPACT", 1))
            if history_assistant_compact is None else bool(history_assistant_compact)
        )
        self.history_keep_full_rounds = max(
            0, int(history_keep_full_rounds if history_keep_full_rounds is not None
                   else _env_int("YOAI_HISTORY_KEEP_FULL_ROUNDS", 3)))
        self.old_assistant_max_chars = max(
            60, int(old_assistant_max_chars if old_assistant_max_chars is not None
                    else _env_int("YOAI_OLD_ASSISTANT_MAX_CHARS", 240)))
        from yoai.tool_output_store import tool_result_slim_v2_enabled
        self.slim_v2 = tool_result_slim_v2_enabled() if slim_v2 is None else bool(slim_v2)
        self.artifact_dir = artifact_dir
        self.model_name = str(model_name or "")
        raw_tokens = (max_tokens if max_tokens is not None
                      else _env_int("YOAI_CONTEXT_SEND_MAX_TOKENS", 0))
        raw_chars = (max_chars if max_chars is not None
                     else _env_int("YOAI_CONTEXT_SEND_MAX_CHARS", 0))
        if raw_tokens <= 0 and raw_chars <= 0:
            try:
                from yoai.model_context import budget_for_model
                derived = int(budget_for_model(self.model_name)["budget_tokens"])
            except Exception:  # noqa: BLE001
                derived = 100_000
            raw_tokens = max(1000, int(derived * 0.9))
        self.max_tokens = max(0, int(raw_tokens or 0))
        self.max_chars = max(0, int(raw_chars or 0))
        self.keep_recent_tools = max(
            0, int(keep_recent_tools if keep_recent_tools is not None
                   else _env_int("YOAI_KEEP_RECENT_TOOL_RESULTS", 2 if self.slim_v2 else 4)))
        self.keep_recent_rounds = max(
            1, int(keep_recent_rounds if keep_recent_rounds is not None
                   else _env_int("YOAI_KEEP_RECENT_ROUNDS", 2)))
        self.tool_output_max_chars = max(200, int(
            tool_output_max_chars if tool_output_max_chars is not None
            else _env_int("YOAI_TOOL_OUTPUT_MAX_CHARS", 4000 if self.slim_v2 else 8000)))
        self.old_tool_output_max_chars = max(120, int(
            old_tool_output_max_chars if old_tool_output_max_chars is not None
            else _env_int("YOAI_OLD_TOOL_OUTPUT_MAX_CHARS", 520 if self.slim_v2 else 600)))
        raw_soft = (soft_max_tokens if soft_max_tokens is not None
                    else _env_int("YOAI_CONTEXT_SOFT_MAX_TOKENS", 24000 if self.slim_v2 else 0))
        self.soft_max_tokens = max(0, int(raw_soft or 0))
        self.arg_preview_chars = max(80, int(arg_preview_chars))
        self.recent_tool_arg_max_chars = max(500, int(recent_tool_arg_max_chars))

    # ---- 预算判定 ---------------------------------------------------------
    @staticmethod
    def _tools_tokens(tools: Any) -> int:
        if not tools:
            return 0
        try:
            raw = tools if isinstance(tools, str) else json.dumps(tools, ensure_ascii=False, default=str)
            return estimate_tokens(raw)
        except Exception:  # noqa: BLE001
            return 0

    def _over_budget(self, messages: list[dict[str, Any]], tools_tokens: int = 0) -> bool:
        if not self.max_tokens and not self.max_chars:
            return False
        chars = tokens = 0
        for m in messages:
            c, t = _message_costs(m)
            chars += c
            tokens += t
        if self.max_chars and chars > self.max_chars:
            return True
        if self.max_tokens and (tokens + max(0, tools_tokens)) > self.max_tokens:
            return True
        return False

    def _msgs_tokens(self, messages: list[dict[str, Any]], tools_tokens: int = 0) -> int:
        total = tools_tokens
        for m in messages:
            total += _message_costs(m if isinstance(m, dict) else {"content": m})[1]
        return total

    def _save_handle(self, inner: str, session_id: str, min_chars: int | None = None) -> str:
        from yoai.tool_output_store import FOLD_STORE_THRESHOLD, save_tool_output
        threshold = FOLD_STORE_THRESHOLD if min_chars is None else max(200, int(min_chars))
        if len(inner) < threshold:
            return ""
        try:
            from pathlib import Path
            d = Path(self.artifact_dir) if self.artifact_dir else None
            return save_tool_output(inner, session_id, data_dir=d)
        except Exception:  # noqa: BLE001
            return ""

    def govern(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """返回 (治理后的消息, 统计)。未变化时返回原列表引用以省拷贝。"""
        if not isinstance(messages, list) or not messages:
            return (messages if isinstance(messages, list) else []), {
                "changed": False, "messages_in": 0, "messages_out": 0,
                "messages_dropped": 0, "messages_shrunk": 0,
                "tool_results_truncated": 0, "tool_results_folded": 0,
                "tool_args_folded": 0, "original_tokens": 0, "final_tokens": 0,
                "saved_tokens": 0, "original_chars": 0, "final_chars": 0,
                "over_budget": False,
            }

        orig_chars = orig_tokens = 0
        for m in messages:
            c, t = _message_costs(m if isinstance(m, dict) else {"content": m})
            orig_chars += c
            orig_tokens += t

        stats: dict[str, Any] = {
            "changed": False,
            "messages_in": len(messages),
            "messages_out": len(messages),
            "messages_dropped": 0,
            "messages_shrunk": 0,
            "tool_results_truncated": 0,
            "tool_results_folded": 0,
            "tool_args_folded": 0,
            "old_assistant_summarized": 0,
            "old_error_replies_compact": 0,
            "original_tokens": orig_tokens,
            "final_tokens": orig_tokens,
            "saved_tokens": 0,
            "original_chars": orig_chars,
            "final_chars": orig_chars,
            "over_budget": False,
        }

        # 只复制 dict 消息；非 dict 原样透传（不破坏未知消息类型）
        out: list[dict[str, Any]] = [dict(m) if isinstance(m, dict) else m for m in messages]
        tools_tokens = self._tools_tokens(tools)
        stats["tools_tokens"] = tools_tokens
        session_id = ""
        try:
            from yoai.models.call_ledger import current_session_id
            session_id = str(current_session_id.get(None) or "")
        except Exception:  # noqa: BLE001
            pass

        # 建立 tool_call_id → (工具名, 参数JSON) 映射，供结构化存根提取路径/命令/查询
        call_meta: dict[str, tuple[str, str]] = {}
        for m in out:
            if not isinstance(m, dict) or m.get("role") != "assistant":
                continue
            for call in (m.get("tool_calls") or []):
                if not isinstance(call, dict):
                    continue
                cid = str(call.get("id") or "")
                fn = call.get("function") or {}
                nm = str(fn.get("name") or m.get("name") or "") if isinstance(fn, dict) else ""
                ar = fn.get("arguments") if isinstance(fn, dict) else ""
                ar_s = ar if isinstance(ar, str) else json.dumps(ar or {}, ensure_ascii=False, default=str)
                if cid:
                    call_meta[cid] = (nm, ar_s)

        # 0. 历史 assistant 分级驻留（仅出站副本，不改 Core 落库与 UI 记录）：
        # 最近 N 个历史轮 + 当前轮原文逐字保留；更早轮次里的纯文本长报告压成要点摘要，
        # 更早的纯网关报错假回复收敛为短占位。同任务内各次调用边界不变，结果确定、缓存稳定。
        if self.history_assistant_compact:
            user_positions = [
                i for i, m in enumerate(out)
                if isinstance(m, dict) and m.get("role") == "user"
            ]
            need = self.history_keep_full_rounds + 1
            if len(user_positions) > need:
                protect_from = user_positions[-need]
                compact_threshold = max(350, self.old_assistant_max_chars + 200)
                for i in range(protect_from):
                    msg = out[i]
                    if (not isinstance(msg, dict) or msg.get("role") != "assistant"
                            or msg.get("tool_calls")):
                        continue
                    c = msg.get("content")
                    if not isinstance(c, str) or not c:
                        continue
                    if _is_gateway_error_reply(c):
                        out[i] = {**msg, "content": _OLD_ERROR_PLACEHOLDER}
                        stats["old_error_replies_compact"] += 1
                    elif len(c) > compact_threshold:
                        summ = _summarize_old_assistant(c, self.old_assistant_max_chars)
                        if len(summ) < len(c):
                            out[i] = {**msg, "content": summ}
                            stats["old_assistant_summarized"] += 1

        tool_indices = [
            i for i, m in enumerate(out)
            if isinstance(m, dict) and m.get("role") == "tool"
        ]
        if self.keep_recent_tools == 0:
            recent_tool_start: int | None = len(out) if tool_indices else None
        elif len(tool_indices) > self.keep_recent_tools:
            recent_tool_start = tool_indices[-self.keep_recent_tools]
        else:
            recent_tool_start = None

        # 记忆检索结果承载事实与原句证据，最后作答常要综合前几次检索结论；
        # 仅按全局 keep_recent_tools=2 折叠会把前几轮检索到的原句证据丢掉。
        # 因此 memory_query 单独保留最近 4 次完整，更早的仍折叠成蒸馏事实存根。
        _tn_by_idx: dict[int, str] = {}
        for _i in tool_indices:
            _cid = str(out[_i].get("tool_call_id") or "")
            _tn_by_idx[_i] = str(out[_i].get("name") or "") or call_meta.get(_cid, ("", ""))[0]
        _mem_tool_indices = [_i for _i in tool_indices if _tn_by_idx.get(_i) == "memory_query"]
        mem_recent_start: int | None = (
            _mem_tool_indices[-4] if len(_mem_tool_indices) > 4 else None
        )

        # 1/2. 工具结果：新的截断到上限；较早的折叠成结构化存根（长结果顺手落句柄可回读）
        prev_tool_sig: tuple[str, str, str] | None = None
        last_tool_idx = -1
        norm_args_cache: dict[int, str] = {}

        def _norm_args_for(idx: int, raw_args: str) -> str:
            # 同一工具结果在相邻去重与只读去重两处共用规范化参数，避免重复 json.loads/dumps
            if idx not in norm_args_cache:
                try:
                    norm_args_cache[idx] = json.dumps(json.loads(raw_args), ensure_ascii=False, sort_keys=True)
                except Exception:
                    norm_args_cache[idx] = str(raw_args or "")
            return norm_args_cache[idx]
        for idx in tool_indices:
            msg = out[idx]
            content = msg.get("content")
            if not isinstance(content, str):
                continue
            cid = str(msg.get("tool_call_id") or "")
            meta_nm, meta_args = call_meta.get(cid, ("", "{}"))
            tool_name = str(msg.get("name") or "") or meta_nm
            is_old = (
                (mem_recent_start is not None and idx < mem_recent_start)
                if tool_name == "memory_query"
                else (recent_tool_start is not None and idx < recent_tool_start)
            )
            _wo, inner, _wc = _unwrap_tool_output(content)
            # 旧工具结果更早落可回读句柄（>=700 字符即可），避免折叠成存根后丢失全文入口
            handle_min = (min(4000, max(700, self.old_tool_output_max_chars + 80))
                          if is_old else None)
            handle = self._save_handle(inner, session_id, min_chars=handle_min) if self.slim_v2 else ""
            if is_old:
                # 记忆检索结果的旧工具输出折叠时给足精简条目存根空间（蒸馏后的 what 行极紧凑），
                # 避免多轮检索后前几轮查到的记忆事实全部丢失，导致最终作答「查过却看不见」。
                fold_cap = max(self.old_tool_output_max_chars, 1100) if tool_name == "memory_query" else self.old_tool_output_max_chars
                folded = _fold_tool_output(
                    content, tool_name, fold_cap,
                    structured=self.slim_v2, call_args=meta_args, handle=handle)
                if folded != content:
                    msg["content"] = folded
                    stats["tool_results_folded"] += 1
            else:
                truncated = _truncate_text(
                    content, self.tool_output_max_chars - (len(handle) + 56 if handle else 0),
                    note=f" · 工具 {tool_name}" if tool_name else "")
                if handle and truncated != content:
                    # 把句柄指针放在 </tool_output> 之内，兼顾包装完整与总长上限
                    wo, tr_inner, wc = _unwrap_tool_output(truncated)
                    ptr = f"\n[完整结果句柄:{handle} 可用 read_tool_output 读取]"
                    truncated = (wo + tr_inner + ptr + wc) if wo else (tr_inner + ptr)
                if truncated != content:
                    msg["content"] = truncated
                    stats["tool_results_truncated"] += 1

            # V2 相同连续重复调用且结果未变：第 2 次起替换为极短防重提示
            if self.slim_v2 and len(content) > 160:
                norm_args = _norm_args_for(idx, meta_args)
                sig = (tool_name, norm_args, content)
                # 两次工具结果之间只隔着 assistant 的 tool_call 决策（中间无新用户消息或其他工具结果）
                only_assistant_between = (
                    idx > last_tool_idx
                    and all(str(m.get("role") or "") == "assistant" for m in out[last_tool_idx + 1:idx])
                )
                if prev_tool_sig is not None and sig == prev_tool_sig and only_assistant_between:
                    msg["content"] = (
                        f"[重复调用拦截：与紧邻上一次 {tool_name} 工具名、参数和返回结果完全相同；"
                        "结果未变化，请勿重复调用，请直接基于已有结果回答或换参数。]"
                    )
                    stats["duplicate_tool_calls_folded"] = stats.get("duplicate_tool_calls_folded", 0) + 1
                    stats["changed"] = True
                    last_tool_idx = idx
                    continue
                prev_tool_sig = sig
                last_tool_idx = idx
            else:
                prev_tool_sig = None
                last_tool_idx = idx

        # 2b. 同上下文非紧邻只读工具去重：仅对显式只读白名单工具，且两次返回字节完全一致、
        # 中间未夹任何非白名单（写/命令/代码/外部副作用）工具结果时才省略重复副本。
        _DEDUP_READONLY = frozenset({
            "file_list", "file_read", "glob_files", "grep_search",
            "web_search", "web_search_multi", "web_fetch",
        })
        if self.slim_v2:
            seen_reads: dict[tuple[str, str], tuple[int, str]] = {}
            last_mut_idx = -1
            for idx in tool_indices:
                msg = out[idx]
                content = msg.get("content")
                if not isinstance(content, str):
                    continue
                cid = str(msg.get("tool_call_id") or "")
                meta_nm, meta_args = call_meta.get(cid, ("", "{}"))
                tool_name = str(msg.get("name") or "") or meta_nm
                if tool_name not in _DEDUP_READONLY:
                    last_mut_idx = idx
                    continue
                if len(content) <= 200 or "只读结果复用：" in content[:60]:
                    continue
                norm_args = _norm_args_for(idx, meta_args)
                key = (tool_name, norm_args)
                _wo, inner, _wc = _unwrap_tool_output(content)
                prev = seen_reads.get(key)
                if prev is not None and prev[0] > last_mut_idx and prev[1] == inner:
                    note = (
                        f"[只读结果复用：本次上下文中已有一次同名同参数 {tool_name} 调用"
                        f"（第 {prev[0]} 条工具结果，原长 {len(content)} 字符），返回内容完全一致，"
                        "且此后未执行写入/命令等修改类操作。请直接沿用先前结果，无需再次调用。]"
                    )
                    msg["content"] = f"{_wo}{note}{_wc}" if (_wo and _wc) else note
                    stats["duplicate_tool_calls_folded"] = stats.get("duplicate_tool_calls_folded", 0) + 1
                else:
                    seen_reads[key] = (idx, inner)

        # 3. assistant 的 tool_calls 参数：旧的折叠；最近的超大参数也设硬上限
        if recent_tool_start is not None:
            old_zone_end = recent_tool_start
            # 一并保留与最近工具结果配对的那条 assistant(tool_calls) 的参数
            j = old_zone_end
            while j > 0 and isinstance(out[j - 1], dict) and out[j - 1].get("role") == "tool":
                j -= 1
            if (j > 0 and isinstance(out[j - 1], dict)
                    and out[j - 1].get("role") == "assistant"
                    and out[j - 1].get("tool_calls")):
                old_zone_end = j - 1
        else:
            old_zone_end = max(
                (i for i, m in enumerate(out)
                 if isinstance(m, dict) and m.get("role") == "user"),
                default=len(out) - 1,
            )
        for idx, msg in enumerate(out):
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            calls = msg.get("tool_calls")
            if not isinstance(calls, list) or not calls:
                continue
            new_calls = copy.deepcopy(calls)
            changed_calls = False
            is_old = idx < old_zone_end
            limit = self.arg_preview_chars if is_old else self.recent_tool_arg_max_chars
            for call in new_calls:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function")
                if not isinstance(fn, dict):
                    continue
                raw_args = fn.get("arguments")
                raw_len = len(raw_args if isinstance(raw_args, str)
                              else json.dumps(raw_args or {}, ensure_ascii=False, default=str))
                if raw_len <= limit:
                    continue
                folded, did_fold = _fold_args(raw_args, preview_chars=self.arg_preview_chars)
                if did_fold:
                    fn["arguments"] = folded
                    changed_calls = True
                    stats["tool_args_folded"] += 1
            if changed_calls:
                msg["tool_calls"] = new_calls

        # 3.5 成本经济软线（仅 V2）：超软线时先收紧旧工具存根与早期 assistant 长文，不动用户消息
        # 增量维护每条消息成本与总量：后续预算检查 O(1)，单条修改只重算该条，避免整表反复 json.dumps/estimate_tokens。
        _costs: list[tuple[int, int]] = [
            _message_costs(m if isinstance(m, dict) else {"content": m}) for m in out
        ]
        _cur_chars = sum(c for c, _ in _costs)
        _cur_tokens = sum(t for _, t in _costs)

        def _refresh_at(i: int) -> None:
            nonlocal _cur_chars, _cur_tokens
            item = out[i] if isinstance(out[i], dict) else {"content": out[i]}
            nc, nt = _message_costs(item)
            oc, ot = _costs[i]
            _cur_chars += nc - oc
            _cur_tokens += nt - ot
            _costs[i] = (nc, nt)

        def _over_now() -> bool:
            return _over_values(_cur_chars, _cur_tokens, self.max_chars, self.max_tokens, tools_tokens)

        if (self.slim_v2 and self.soft_max_tokens > 0
                and (_cur_tokens + tools_tokens) > self.soft_max_tokens
                and (not self.max_tokens or self.soft_max_tokens >= 4000)):
            keep_from = tool_indices[-2] if len(tool_indices) >= 2 else (tool_indices[0] if tool_indices else len(out))
            for idx in tool_indices:
                if idx >= keep_from:
                    continue
                msg = out[idx]
                content = msg.get("content")
                if not isinstance(content, str) or len(content) <= 360:
                    continue
                cid = str(msg.get("tool_call_id") or "")
                _mn, meta_args = call_meta.get(cid, (str(msg.get("name") or ""), "{}"))
                folded = _fold_tool_output(
                    content, str(msg.get("name") or _mn), 360,
                    structured=True, call_args=meta_args, handle="")
                if folded != content:
                    msg["content"] = folded
                    _refresh_at(idx)
                    stats["tool_results_folded"] += 1
            if (_cur_tokens + tools_tokens) > self.soft_max_tokens:
                user_idx = [i for i, m in enumerate(out)
                            if isinstance(m, dict) and m.get("role") == "user"]
                protect_from = user_idx[-2] if len(user_idx) >= 2 else (user_idx[0] if user_idx else len(out))
                for idx in range(protect_from):
                    msg = out[idx]
                    if isinstance(msg, dict) and msg.get("role") == "assistant":
                        c = msg.get("content")
                        if isinstance(c, str) and len(c) > 600:
                            msg["content"] = _truncate_text(c, 450, note=" · 历史要点软线")
                            _refresh_at(idx)
                            stats["messages_shrunk"] += 1

        # 4. 总量超预算：逐层收紧
        if _over_now():
            # 4a. 所有工具结果再收紧一档（最近的保留稍多，其余压到短存根）
            for idx in tool_indices:
                msg = out[idx]
                content = msg.get("content")
                if not isinstance(content, str):
                    continue
                is_last = idx == tool_indices[-1]
                cap = 1200 if is_last else 300
                if len(content) > cap:
                    folded = _fold_tool_output(content, str(msg.get("name") or ""), cap)
                    if folded != content:
                        msg["content"] = folded
                        _refresh_at(idx)
                        stats["tool_results_folded"] += 1
            # 4b. 所有 assistant 工具参数折叠为预览
            for _mi in range(len(out)):
                msg = out[_mi]
                if not isinstance(msg, dict) or msg.get("role") != "assistant":
                    continue
                calls = msg.get("tool_calls")
                if not isinstance(calls, list):
                    continue
                new_calls = copy.deepcopy(calls)
                changed_calls = False
                for call in new_calls:
                    fn = call.get("function") if isinstance(call, dict) else None
                    if not isinstance(fn, dict):
                        continue
                    raw_args = fn.get("arguments")
                    raw_len = len(raw_args if isinstance(raw_args, str)
                                  else json.dumps(raw_args or {}, ensure_ascii=False, default=str))
                    if raw_len <= self.arg_preview_chars:
                        continue
                    folded, did_fold = _fold_args(raw_args, preview_chars=self.arg_preview_chars)
                    if did_fold:
                        fn["arguments"] = folded
                        changed_calls = True
                        stats["tool_args_folded"] += 1
                if changed_calls:
                    msg["tool_calls"] = new_calls
                    _refresh_at(_mi)

        # 4c. 仍超预算：按完整用户轮丢弃最旧历史（保留 keep_recent_rounds 轮）
        dropped_indices: set[int] = set()
        if _over_now():
            segments: list[list[int]] = []
            cur: list[int] = []
            for idx, msg in enumerate(out):
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role")
                if role == "system":
                    continue
                if role == "user" and cur:
                    segments.append(cur)
                    cur = [idx]
                else:
                    cur.append(idx)
            if cur:
                segments.append(cur)
            dropped_msgs = 0
            # out 在本循环内未被修改，进入循环前超预算为真时每次都为真，无需反复重算整表成本
            while segments and len(segments) > self.keep_recent_rounds:
                seg = segments.pop(0)
                dropped_indices.update(seg)
                dropped_msgs += len(seg)
            if dropped_msgs:
                # 把省略提示挂到第一条 system（或新建一条），保留可见审计线索
                note = (f"[上下文治理：为控制上下文预算，已省略较早的 {dropped_msgs} 条消息；"
                        "请基于保留的最近对话继续，必要时再向用户确认。]")
                out = [m for i, m in enumerate(out) if i not in dropped_indices]
                sys_idx = next(
                    (i for i, m in enumerate(out)
                     if isinstance(m, dict) and m.get("role") == "system"), None)
                if sys_idx is not None:
                    old_content = out[sys_idx].get("content")
                    if isinstance(old_content, str):
                        out[sys_idx] = {**out[sys_idx],
                                        "content": old_content.rstrip() + "\n\n" + note}
                    else:
                        out[sys_idx] = {**out[sys_idx], "content": note}
                else:
                    out.insert(0, {"role": "system", "content": note})
                stats["messages_dropped"] += dropped_msgs
                _costs = [
                    _message_costs(m if isinstance(m, dict) else {"content": m}) for m in out
                ]
                _cur_chars = sum(c for c, _ in _costs)
                _cur_tokens = sum(t for _, t in _costs)

        # 5. 最后兜底：逐条缩短（保护 system；最后一条 user 最后才动）
        shrunk_indices: set[int] = set()
        if _over_now():
            last_user_idx = max(
                (i for i, m in enumerate(out)
                 if isinstance(m, dict) and m.get("role") == "user"),
                default=-1,
            )
            for _ in range(400):
                if not _over_now():
                    break
                best_idx = -1
                best_size = 0
                # 先缩非 system、非最后 user 的最长字符串消息
                for i, msg in enumerate(out):
                    if i == last_user_idx or not isinstance(msg, dict):
                        continue
                    if msg.get("role") == "system":
                        continue
                    content = msg.get("content")
                    if isinstance(content, str) and len(content) > 160:
                        if len(content) > best_size:
                            best_size, best_idx = len(content), i
                if best_idx < 0 and last_user_idx >= 0:
                    msg = out[last_user_idx]
                    content = msg.get("content") if isinstance(msg, dict) else None
                    if isinstance(content, str) and len(content) > 120:
                        best_size, best_idx = len(content), last_user_idx
                if best_idx < 0:
                    break
                msg = out[best_idx]
                content = str(msg.get("content"))
                target_len = max(80, int(len(content) * 0.55))
                if target_len >= len(content):
                    target_len = len(content) - 40
                if target_len < 40:
                    break
                out[best_idx] = {**msg, "content": _truncate_text(
                    content, target_len, note=" · 预算兜底")}
                _refresh_at(best_idx)
                shrunk_indices.add(best_idx)
            stats["messages_shrunk"] = len(shrunk_indices)

        # 统计最终体量与变化标记
        final_chars = _cur_chars
        final_tokens = _cur_tokens
        stats["final_chars"] = final_chars
        stats["final_tokens"] = final_tokens
        stats["saved_tokens"] = max(0, orig_tokens - final_tokens)
        stats["messages_out"] = len(out)
        stats["over_budget"] = _over_now()
        stats["changed"] = bool(
            stats["messages_dropped"] or stats["messages_shrunk"]
            or stats["tool_results_truncated"] or stats["tool_results_folded"]
            or stats["tool_args_folded"] or stats.get("duplicate_tool_calls_folded", 0)
            or stats.get("old_assistant_summarized", 0) or stats.get("old_error_replies_compact", 0)
            or final_chars != orig_chars
            or len(out) != len(messages)
        )
        if not stats["changed"]:
            return messages, stats
        return out, stats


def govern_messages(
    messages: list[dict[str, Any]],
    *,
    model_name: str = "",
    tools: list[dict[str, Any]] | None = None,
    **kwargs: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """便捷入口：新建治理器并处理一次出站消息。"""
    return ContextGovernor(model_name=model_name, **kwargs).govern(messages, tools=tools)