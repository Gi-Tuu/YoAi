"""超长工具结果句柄落盘与只读句柄回读工具（阶段 2.3.3）。

安全约束：
- 文件存放在 `runs/tool_outputs/<session_hash8>/<handle>.txt`，按会话哈希分目录；
- handle 只能是 `8位hex_12位hex`，拒绝一切路径分隔符与遍历字符；
- 回读时校验 handle 的会话前缀与当前会话 `session_id` 匹配，跨会话一律拒绝读取；
- 只写一次（按内容哈希去重），出站副本治理异常或写盘失败不阻断主模型调用。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

_HANDLE_RE = re.compile(r"^([0-9a-f]{8})_([0-9a-f]{12})$")
FOLD_STORE_THRESHOLD = 4000


def tool_result_slim_v2_enabled() -> bool:
    return os.environ.get("YOAI_TOOL_RESULT_SLIM_V2", "1").strip().lower() not in (
        "0", "off", "false", "no", "关")


def session_hash8(session_id: str | None) -> str:
    sid = str(session_id or "default")
    return hashlib.sha1(sid.encode("utf-8", errors="replace")).hexdigest()[:8]


def _root_dirs(data_dir: Path | None = None) -> list[Path]:
    roots: list[Path] = []
    if data_dir is not None:
        roots.append(Path(data_dir) / "runs" / "tool_outputs")
    try:
        from yoai.models.call_ledger import current_ledger_path
        lp = current_ledger_path.get(None)
        if lp:
            roots.append(Path(lp).parent / "runs" / "tool_outputs")
    except Exception:  # noqa: BLE001
        pass
    if not roots:
        env_dir = os.environ.get("YOAI_DATA_DIR", "").strip()
        if env_dir:
            roots.append(Path(env_dir) / "runs" / "tool_outputs")
    # 去重保序
    seen: set[str] = set()
    out: list[Path] = []
    for r in roots:
        key = str(r.resolve()) if r.exists() else str(r.absolute())
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def save_tool_output(content: str, session_id: str | None, data_dir: Path | None = None) -> str:
    """把完整工具结果写入当前会话句柄文件；返回句柄字符串，失败返回空串。"""
    roots = _root_dirs(data_dir)
    if not roots:
        return ""
    sh = session_hash8(session_id)
    digest = hashlib.sha1(content.encode("utf-8", errors="replace")).hexdigest()[:12]
    handle = f"{sh}_{digest}"
    for root in roots[:1]:
        target_dir = root / sh
        target = target_dir / f"{handle}.txt"
        try:
            if target.exists():
                return handle
            target_dir.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(content, encoding="utf-8")
            try:
                tmp.replace(target)
            except OSError:
                tmp.unlink(missing_ok=True)
                if not target.exists():
                    return ""
            return handle
        except OSError:
            continue
    return ""


def read_tool_output_slice(
    handle: str,
    session_id: str | None,
    start: int = 0,
    end: int = 4000,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """校验归属后按字符区间读取完整工具结果。"""
    raw = str(handle or "").strip()
    m = _HANDLE_RE.match(raw)
    if not m:
        return {"ok": False, "error": "句柄格式不正确（应为 16 位十六进制前缀格式）"}
    if m.group(1) != session_hash8(session_id):
        return {"ok": False, "error": "无权读取其他会话的工具结果（句柄不属于当前会话）"}
    s = max(0, int(start or 0))
    e = max(s, min(int(end or (s + 4000)), s + 20000))
    for root in _root_dirs(data_dir):
        target = (root / m.group(1) / f"{raw}.txt").resolve()
        base = (root / m.group(1)).resolve()
        if base not in target.parents:
            continue
        if target.is_file():
            try:
                text = target.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                return {"ok": False, "error": f"读取失败：{exc}"}
            total = len(text)
            return {
                "ok": True, "handle": raw, "total_chars": total,
                "start": s, "end": min(e, total), "content": text[s:e],
            }
    return {"ok": False, "error": "未找到该句柄对应的工具结果（可能已被清理）"}


def build_read_tool_output_spec(agent_getter: Any) -> Any:
    """构造只读句柄回读工具 `read_tool_output`。"""
    from yai_core import build_spec

    def read_tool_output(handle: str, start: int = 0, end: int = 4000) -> str:
        """读取已折叠工具结果的原文片段（只读）。参数 handle 来自折叠存根末尾的句柄号，start/end 为字符下标。"""
        agent = agent_getter()
        cc = getattr(agent, "change_context", None) or {}
        sid = str(cc.get("session_id") or "") if isinstance(cc, dict) else ""
        data_dir = getattr(agent, "_data_dir", None)
        res = read_tool_output_slice(handle, sid, start, end, data_dir=data_dir)
        return json.dumps(res, ensure_ascii=False)

    return build_spec(read_tool_output)
