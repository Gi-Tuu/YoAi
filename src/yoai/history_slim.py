"""跨轮历史三段瘦身与轻量工具痕迹索引（阶段 2.4）。

严格边界：
- 只改 `ConversationMemory.history()` 喂给模型的读视图；
- UI 用的 `history_full()` / `history_with_indices()` 与底层 SQLite 一字不动；
- 全部本地规则抽取、零额外模型调用、输出确定性（同输入必得同字节，保护前缀缓存）；
- 工具痕迹旁路存在独立 JSON（`model_tool_traces.json`），按 assistant 正文哈希索引，
  不写进 SQLite assistant 正文，UI 永远看不到，撤回隐藏消息时也自然不会出现在读视图。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

_URL_RE = re.compile(r"https?://[^\s，。；）)]+")
_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s，。；）)]+|[\w\-.]+(?:/[\w\-.]+)+\.\w{1,6}")
_KEY_LINE_RE = re.compile(r"(?:^|\n)\s*(?:#{1,4}\s+|[-*]\s+\*\*|结论|关键|原因|方案|下一步|结果|注意)")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|元|个|条|次|秒|分钟|小时|天|tok|tokens|MB|GB|ms|kb)?")


def history_slim_v2_enabled() -> bool:
    return os.environ.get("YOAI_HISTORY_SLIM_V2", "1").strip().lower() not in (
        "0", "off", "false", "no", "关")


def _text_of(msg: Any) -> str:
    c = getattr(msg, "content", "") if not isinstance(msg, dict) else msg.get("content", "")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(str(b.get("text", "")) for b in c if isinstance(b, dict))
    return str(c or "")


def _clone_with_content(msg: Any, new_text: str) -> Any:
    if isinstance(msg, dict):
        out = dict(msg)
        out["content"] = new_text
        return out
    try:
        from dataclasses import replace
        return replace(msg, content=new_text)
    except Exception:  # noqa: BLE001
        try:
            from yai_core.types import ChatMessage
            return ChatMessage(role=str(getattr(msg, "role", "assistant")), content=new_text)
        except Exception:  # noqa: BLE001
            return msg


def summarize_assistant(text: str, cap: int = 320) -> str:
    """本地规则提炼长回复要点：保留首段结论、URL、文件路径、要点行与关键数字。"""
    t = " ".join(str(text or "").split())
    if not t or len(t) <= cap:
        return t
    raw_lines = [ln.strip() for ln in str(text).splitlines() if ln.strip()]
    parts: list[str] = []
    # 1. 开头第一段核心结论（截到 110 字）
    if raw_lines:
        parts.append(raw_lines[0][:110])
    # 2. 标题/要点行（最多 3 行，每行 55 字）
    heads = [ln.strip("#*- ")[:55] for ln in raw_lines if ln.lstrip().startswith(("#", "- ", "* "))][:3]
    parts.extend(heads)
    joined = "；".join(p for p in parts if p)
    # 3. 所有关键 URL 与路径优先保留
    urls = list(dict.fromkeys(_URL_RE.findall(text)))[:4]
    paths = list(dict.fromkeys(_PATH_RE.findall(text)))[:4]
    extras = urls + paths
    result = joined[:max(40, cap - 60)]
    tail_items = extras[:6]
    if tail_items:
        extra_str = " | " + " ".join(tail_items)
        room = max(0, cap - len(result) - 4)
        extra_str = extra_str[:room]
    else:
        extra_str = ""
    out = (result + extra_str).strip("； ")
    if len(out) > cap:
        out = out[:cap - 1] + "…"
    return out


def format_tool_trace(items: list[dict[str, Any]], max_chars: int = 380) -> str:
    """把本轮工具事件压成一行极短索引：工具(关键参数) -> 状态/首条来源。"""
    chunks: list[str] = []
    for it in items[:8]:
        name = str(it.get("tool") or "").strip()
        if not name:
            continue
        args = it.get("arguments")
        arg_hint = ""
        if isinstance(args, dict) and args:
            for k in ("query", "path", "command", "url", "pattern", "need", "handle"):
                if k in args and args[k]:
                    arg_hint = str(args[k])[:48]
                    break
            if not arg_hint:
                arg_hint = str(next(iter(args.values())))[:40]
        status = "✓" if it.get("ok", True) else "✗"
        detail = str(it.get("hint") or "")[:60]
        entry = f"{name}({arg_hint}){status}"
        if detail:
            entry += f" {detail}"
        chunks.append(entry)
    text = "；".join(chunks)
    if len(text) > max_chars:
        text = text[:max_chars - 1] + "…"
    return text


def _trace_path(actions_dir: Path | None) -> Path | None:
    return Path(actions_dir) / "model_tool_traces.json" if actions_dir else None


def _text_key(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def save_tool_trace(actions_dir: Path | None, session_id: str, assistant_text: str,
                    items: list[dict[str, Any]]) -> None:
    """旁路保存本轮工具索引（键为 assistant 正文哈希，UI/SQLite 完全不可见）。"""
    if not items or not str(assistant_text or "").strip():
        return
    p = _trace_path(actions_dir)
    if p is None:
        return
    try:
        data: dict[str, Any] = {}
        if p.exists():
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        trace_str = format_tool_trace(items)
        if not trace_str:
            return
        bucket = data.setdefault(str(session_id or "default"), {})
        if isinstance(bucket, dict):
            bucket[_text_key(assistant_text)] = trace_str
            # 每会话最多保留最近 60 条索引，防止旁路文件膨胀
            if len(bucket) > 60:
                for old_k in list(bucket.keys())[:-60]:
                    bucket.pop(old_k, None)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception:  # noqa: BLE001 - 旁路索引失败不影响主任务
        pass


def load_tool_traces(actions_dir: Path | None, session_id: str) -> dict[str, str]:
    p = _trace_path(actions_dir)
    if p is None or not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        bucket = data.get(str(session_id or "default"), {}) if isinstance(data, dict) else {}
        return dict(bucket) if isinstance(bucket, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def slim_history_pairs(pairs: list[tuple[int, Any]],
                       traces: dict[str, str] | None = None) -> list[Any]:
    """三段式历史读视图：最近 2 轮原文、第 3~6 轮分级压缩、更早轮要点化，附工具索引。

    不改消息条数（保持 user/assistant 角色与顺序，避免破坏 API 角色配对与前缀稳定性），
    只在模型视图副本上替换过长的 assistant 文本并在对应尾部附上轻量工具索引。
    """
    traces = traces or {}
    user_pos = [
        i for i, (_, m) in enumerate(pairs)
        if str(getattr(m, "role", "") if not isinstance(m, dict) else m.get("role", "")) == "user"
    ]
    n_u = len(user_pos)
    # 第 3 轮与第 6 轮分界下标（按 user 消息位置算）
    cut_r3 = user_pos[n_u - 3] if n_u >= 3 else 0
    cut_r5 = user_pos[n_u - 5] if n_u >= 5 else 0
    cut_r7 = user_pos[n_u - 7] if n_u >= 7 else 0

    out: list[Any] = []
    for idx, (_, msg) in enumerate(pairs):
        role = str(getattr(msg, "role", "") if not isinstance(msg, dict) else msg.get("role", ""))
        text = _text_of(msg)
        new_text = text
        if role == "assistant" and text.strip():
            # 追加跨轮工具痕迹（若该条原文有旁路索引）
            trace = traces.get(_text_key(text), "")
            if idx >= cut_r3:
                # 最近 2 轮：原文一字不动（仅在确有工具索引时尾部附极短索引）
                pass
            elif idx >= cut_r5:
                # 第 3～4 轮：超 1200 字压到 600 字要点
                if len(text) > 1200:
                    new_text = summarize_assistant(text, cap=600)
            elif idx >= cut_r7:
                # 第 5～6 轮：超 800 字压到 400 字要点
                if len(text) > 800:
                    new_text = summarize_assistant(text, cap=400)
            else:
                # 第 7 轮及更早：超 360 字压到 300 字要点（治长报告滚雪球）
                if len(text) > 360:
                    new_text = summarize_assistant(text, cap=300)
            if trace:
                new_text = f"{new_text}\n\n[历史工具索引：{trace}]"
        elif role == "user" and idx < cut_r7 and len(text) > 1200:
            new_text = text[:700] + "\n…[前文用户输入过长已截断，保留开头与结尾]…\n" + text[-350:]
        out.append(_clone_with_content(msg, new_text) if new_text != text else msg)
    return out
