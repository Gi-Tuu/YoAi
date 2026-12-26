"""Desktop runtime 共用的基础函数（数据目录、日志、用量与本地搜索）。

从 ``yoai_runtime.py`` 拆出，供各 Runtime mixin 复用。``_data_dir`` 仍会在
``yoai_runtime`` 模块上保留同名引用；测试/宿主 monkeypatch 该引用时，
``runtime_data_dir()`` 会优先走被替换后的函数，避免拆分后失联。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve()


def _data_dir() -> Path:
    """数据目录（对齐旧端便携语义：exe/runtime 同级的 output）。
    优先级：① 宿主显式传 YOAI_DATA_DIR；② dist/runtime → dist/output（旧端
    数据连续性）；③ yoai.agent._default_data_dir()（源码开发态=项目根/output）。
    """
    env = os.environ.get("YOAI_DATA_DIR", "").strip()
    if env:
        path = Path(env).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    sibling = _HERE.parent.parent / "output"
    if _HERE.parent.name == "runtime" and sibling.is_dir():
        return sibling
    from yoai.agent import _default_data_dir
    return _default_data_dir()


def _runtime_override(name: str, fallback: Any) -> Any:
    """兼容测试/宿主 monkeypatch ``yoai_runtime`` 模块上的同名辅助函数。"""
    mod = sys.modules.get("yoai_runtime")
    fn = getattr(mod, name, None) if mod is not None else None
    return fn if callable(fn) else fallback


def runtime_data_dir() -> Path:
    """取当前生效的数据目录：兼容 monkeypatch ``yoai_runtime._data_dir``。"""
    return _runtime_override("_data_dir", _data_dir)()


def runtime_task_timeout_s() -> float:
    """单轮任务超时：兼容 monkeypatch ``yoai_runtime._task_timeout_s``。"""
    return _runtime_override("_task_timeout_s", _task_timeout_s)()


def runtime_claim_guard_enabled() -> bool:
    """宣称完成护栏开关：兼容 monkeypatch ``yoai_runtime._claim_guard_enabled``。"""
    return bool(_runtime_override("_claim_guard_enabled", _claim_guard_enabled)())


def runtime_action_guard_enabled() -> bool:
    """空头行动承诺护栏开关：兼容 monkeypatch ``yoai_runtime._action_guard_enabled``。"""
    return bool(_runtime_override("_action_guard_enabled", _action_guard_enabled)())


def runtime_verify_repair_enabled() -> bool:
    """验收失败返工开关：兼容 monkeypatch ``yoai_runtime._verify_repair_enabled``。"""
    return bool(_runtime_override("_verify_repair_enabled", _verify_repair_enabled)())


def runtime_self_check_enabled() -> bool:
    """高风险任务收尾自检开关：兼容 monkeypatch ``yoai_runtime._self_check_enabled``。"""
    return bool(_runtime_override("_self_check_enabled", _self_check_enabled)())


def _gate_blocked_tools(agent: Any) -> tuple[str, ...]:
    """本轮被长期记忆门控拦下的工具名。

    为什么需要（2026-12-09）：Core 只在 gate 通过**之后**才发 TOOL_CALL 事件，
    被门控拒绝的调用只有收据（status=not_started）、没有 TOOL_CALL。采集器因此
    拿不到工具名，这类轮次会掉进 (untagged)——看板就看不出"模型反复想写记忆
    却被拒"，而这正是 RSI 最该盯的信号。这里从门控自己的记录里取回来。
    """
    gate = getattr(agent, "memory_gate", None)
    blocked = getattr(gate, "blocked_tools", None)
    if not callable(blocked):
        return ()
    try:
        return tuple(str(t) for t in blocked() or ())
    except Exception:  # noqa: BLE001 - 取不到门控记录就按旧规则算，不反噬收尾
        return ()


_HIGH_RISK_TOOLS = frozenset({
    "shell_run", "computer_batch", "computer_task",
    "mouse_action", "key_action", "window_action",
    "blender_run", "blender_render", "model_compose_blender", "model_compose_web3d",
    "file_create", "file_patch", "proj_write", "proj_patch", "revert_file_change",
    "forget_fact", "forget_event",
})


def _task_timeout_s() -> float:
    """单轮任务总时长上限（秒），默认 1800；YOAI_TASK_TIMEOUT_S=0 关闭。"""
    try:
        value = float(os.environ.get("YOAI_TASK_TIMEOUT_S", "1800").strip())
    except ValueError:
        value = 1800.0
    return value if value > 0 else 0.0


def _looks_like_tool_error_preview(tool_name: str, preview: Any) -> bool:
    """识别 Core TOOL_RESULT（ok=True）正文里的业务失败，不误伤正常文本提到 error 的情况。"""
    text = str(preview or "").strip()
    if not text or not text.startswith("{"):
        return False
    import re
    head = text[:240]
    if re.search(r'^\{\s*"error"\s*:\s*(\{[^\}]{2,}|"(?!\s*")[^"]{2,})', head):
        return True
    if str(tool_name or "") in ("web_search", "multi_search") and re.search(
        r'"succeeded"\s*:\s*\[\s*\]', head
    ):
        return True
    return False


def _append_run_usage(rec: dict[str, Any]) -> None:
    try:
        base = runtime_data_dir() / "runs"
        base.mkdir(parents=True, exist_ok=True)
        with open(base / "usage.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _usage_snapshot(provider: Any) -> dict[str, int]:
    raw = getattr(provider, "total_usage", None)
    if not isinstance(raw, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    return {k: int(raw.get(k, 0) or 0) for k in
            ("prompt_tokens", "completion_tokens", "total_tokens")}


def _claim_guard_enabled() -> bool:
    """「宣称完成但无工具收据」护栏开关。默认开。

    关掉（YOAI_CLAIM_GUARD=0）只是不再追问——模型的假宣称照样会出现，
    只是证据系统仍会如实记成 not_verifiable（无收据 → 不算成功）。
    """
    return os.environ.get("YOAI_CLAIM_GUARD", "1") != "0"


def _action_guard_enabled() -> bool:
    """「承诺重试/继续但 0 工具执行」护栏开关。默认开（YOAI_ACTION_GUARD=0 关闭）。"""
    return os.environ.get("YOAI_ACTION_GUARD", "1") != "0"


def _verify_repair_enabled() -> bool:
    """验收 verified_failure 后自动带原因返工的开关。默认开。"""
    return os.environ.get("YOAI_VERIFY_REPAIR", "1") != "0"


def _self_check_enabled() -> bool:
    """高风险操作收尾前强制读状态/跑检查的自检开关。默认开。"""
    return os.environ.get("YOAI_SELF_CHECK", "1") != "0"


def _first_line(lines: Any) -> str:
    """导入知识时给无标题段落生成标题：取第一行非空文本的前 60 字。"""
    if isinstance(lines, str):
        lines = [lines]
    for line in lines or []:
        text = str(line or "").strip().lstrip("#>*- ").strip()
        if text:
            return text[:60]
    return "未命名知识"


def _log(msg: str) -> None:
    """日志只走 stderr，stdout 保持协议纯净。"""
    print(f"[yoai-runtime] {msg}", file=sys.stderr, flush=True)


def search_local(query, history_dir, sessions, actions, root, cancelled):
    """Search visible history by original ordinal and workspace names without switching agents."""
    import sqlite3
    from contextlib import closing
    from yoai.bootstrap import clean_final_text

    hits, files = [], []
    needle = query.lower()
    partial = False
    for sid in sessions:
        if cancelled.is_set() or len(hits) >= 80:
            partial = True
            break
        db = history_dir / (sid + ".db")
        if db.parent != history_dir or not db.is_file() or db.is_symlink():
            continue
        try:
            raw = str(db.resolve())
            if raw.startswith("\\\\?\\"):
                raw = raw[4:]
            with closing(sqlite3.connect(Path(raw).as_uri()+"?mode=ro", uri=True, timeout=.15)) as conn:
                conn.execute("BEGIN")
                count = conn.execute("SELECT count(*) FROM history WHERE scope=?", (sid,)).fetchone()[0]
                hidden = actions.hidden_indices(sid, count)
                rows = conn.execute("SELECT role,content FROM history WHERE scope=? ORDER BY id DESC", (sid,))
                for n, (role, content) in enumerate(rows):
                    if cancelled.is_set() or len(hits) >= 80:
                        partial = True
                        break
                    idx = count-1-n
                    if idx in hidden or role not in ("user","assistant") or not isinstance(content, str):
                        continue
                    text = clean_final_text(content) if role == "assistant" else content
                    pos = text.lower().find(needle)
                    if pos >= 0:
                        hits.append(dict(sid=sid, idx=idx, role=role,
                                         text=text[max(0,pos-36):pos+len(query)+70]))
        except (sqlite3.Error, OSError):
            partial = True

    if root:
        visited = 0
        skipped = {".git","node_modules","__pycache__",".venv","target"}
        for directory, dirs, names in os.walk(root):
            if cancelled.is_set() or visited >= 16000 or len(files) >= 60:
                partial = True
                break
            dirs[:] = [d for d in dirs if d not in skipped and not (Path(directory)/d).is_symlink()
                       and not getattr(Path(directory)/d, "is_junction", lambda: False)()]
            visited += 1
            for name in names:
                visited += 1
                if cancelled.is_set() or visited > 16000 or len(files) >= 60:
                    partial = True
                    break
                path = Path(directory)/name
                rel = path.relative_to(root).as_posix()
                if needle in rel.lower() and not path.is_symlink():
                    files.append(rel)
    return dict(hits=hits, files=files, partial=partial)