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


def _fold_tool_output(text: str, tool_name: str, cap_chars: int) -> str:
    """较早工具输出折叠成短存根；保留 <tool_output> 包装边界。"""
    if len(text) <= cap_chars:
        return text
    wrapped_open = ""
    wrapped_close = ""
    inner = text
    if text.startswith(_TOOL_OPEN):
        open_nl = text.find("\n")
        close_at = text.rfind(_TOOL_CLOSE)
        if open_nl != -1 and close_at != -1 and close_at > open_nl:
            wrapped_open = text[:open_nl + 1]
            wrapped_close = "\n" + _TOOL_CLOSE
            inner = text[open_nl + 1:close_at]
            if inner.endswith("\n"):
                inner = inner[:-1]
    name = (tool_name or "未知").strip()[:40]
    prefix = f"[较早工具输出已折叠 · 工具 {name} · 原长 {len(text)} 字符]\n"
    available = cap_chars - len(prefix) - len(wrapped_open) - len(wrapped_close)
    if available < 32:
        available = 32
    preview = _truncate_text(inner, available)
    folded = prefix + preview
    return (wrapped_open + folded + wrapped_close) if wrapped_open else folded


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
    ) -> None:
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
                   else _env_int("YOAI_KEEP_RECENT_TOOL_RESULTS", 4)))
        self.keep_recent_rounds = max(
            1, int(keep_recent_rounds if keep_recent_rounds is not None
                   else _env_int("YOAI_KEEP_RECENT_ROUNDS", 2)))
        self.tool_output_max_chars = max(200, int(
            tool_output_max_chars if tool_output_max_chars is not None
            else _env_int("YOAI_TOOL_OUTPUT_MAX_CHARS", 8000)))
        self.old_tool_output_max_chars = max(120, int(
            old_tool_output_max_chars if old_tool_output_max_chars is not None
            else _env_int("YOAI_OLD_TOOL_OUTPUT_MAX_CHARS", 600)))
        self.arg_preview_chars = max(80, int(arg_preview_chars))
        self.recent_tool_arg_max_chars = max(500, int(recent_tool_arg_max_chars))

    # ---- 预算判定 ---------------------------------------------------------
    def _over_budget(self, messages: list[dict[str, Any]]) -> bool:
        if not self.max_tokens and not self.max_chars:
            return False
        chars = tokens = 0
        for m in messages:
            c, t = _message_costs(m)
            chars += c
            tokens += t
        if self.max_chars and chars > self.max_chars:
            return True
        if self.max_tokens and tokens > self.max_tokens:
            return True
        return False

    def govern(self, messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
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
            "original_tokens": orig_tokens,
            "final_tokens": orig_tokens,
            "saved_tokens": 0,
            "original_chars": orig_chars,
            "final_chars": orig_chars,
            "over_budget": False,
        }

        # 只复制 dict 消息；非 dict 原样透传（不破坏未知消息类型）
        out: list[dict[str, Any]] = [dict(m) if isinstance(m, dict) else m for m in messages]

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

        # 1/2. 工具结果：新的截断到上限；较早的折叠成短存根
        for idx in tool_indices:
            msg = out[idx]
            content = msg.get("content")
            if not isinstance(content, str):
                continue
            tool_name = str(msg.get("name") or "")
            is_old = recent_tool_start is not None and idx < recent_tool_start
            if is_old:
                folded = _fold_tool_output(content, tool_name, self.old_tool_output_max_chars)
                if folded != content:
                    msg["content"] = folded
                    stats["tool_results_folded"] += 1
            else:
                truncated = _truncate_text(
                    content, self.tool_output_max_chars,
                    note=f" · 工具 {tool_name}" if tool_name else "")
                if truncated != content:
                    msg["content"] = truncated
                    stats["tool_results_truncated"] += 1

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

        # 4. 总量超预算：逐层收紧
        if self._over_budget(out):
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
                        stats["tool_results_folded"] += 1
            # 4b. 所有 assistant 工具参数折叠为预览
            for msg in out:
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

        # 4c. 仍超预算：按完整用户轮丢弃最旧历史（保留 keep_recent_rounds 轮）
        dropped_indices: set[int] = set()
        if self._over_budget(out):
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
            while segments and len(segments) > self.keep_recent_rounds and self._over_budget(out):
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

        # 5. 最后兜底：逐条缩短（保护 system；最后一条 user 最后才动）
        shrunk_indices: set[int] = set()
        if self._over_budget(out):
            last_user_idx = max(
                (i for i, m in enumerate(out)
                 if isinstance(m, dict) and m.get("role") == "user"),
                default=-1,
            )
            for _ in range(400):
                if not self._over_budget(out):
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
                shrunk_indices.add(best_idx)
            stats["messages_shrunk"] = len(shrunk_indices)

        # 统计最终体量与变化标记
        final_chars = final_tokens = 0
        for m in out:
            c, t = _message_costs(m if isinstance(m, dict) else {"content": m})
            final_chars += c
            final_tokens += t
        stats["final_chars"] = final_chars
        stats["final_tokens"] = final_tokens
        stats["saved_tokens"] = max(0, orig_tokens - final_tokens)
        stats["messages_out"] = len(out)
        stats["over_budget"] = self._over_budget(out)
        stats["changed"] = bool(
            stats["messages_dropped"] or stats["messages_shrunk"]
            or stats["tool_results_truncated"] or stats["tool_results_folded"]
            or stats["tool_args_folded"] or final_chars != orig_chars
            or len(out) != len(messages)
        )
        if not stats["changed"]:
            return messages, stats
        return out, stats


def govern_messages(
    messages: list[dict[str, Any]],
    *,
    model_name: str = "",
    **kwargs: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """便捷入口：新建治理器并处理一次出站消息。"""
    return ContextGovernor(model_name=model_name, **kwargs).govern(messages)