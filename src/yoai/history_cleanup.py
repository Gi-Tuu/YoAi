"""存量会话历史上下文清理（阶段 1.4）：隐藏 `[模型网关错误]` 行与护栏内部 nudge 行。

原则：
- 只通过 `ConversationActions` 写「隐藏区间」，绝不删改 SQLite `history` 原表；
- 默认 dry-run 只读（SQLite 以 `mode=ro` 打开，不产生 -wal/-shm 写入）；
- `--apply` 前自动把 `conversation_actions.jsonl` 备份到 `backups/history_cleanup_<时间戳>/`，
  可用 `restore_cleanup()` 一键还原。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from yoai.history_persistence import is_internal_nudge_text

GATEWAY_ERROR_PREFIX = "[模型网关错误]"


@dataclass
class SessionCleanupPlan:
    session_id: str
    db_path: str
    total_rows: int = 0
    already_hidden: list[int] = field(default_factory=list)
    target_rows: list[dict[str, Any]] = field(default_factory=list)  # 本次新要隐藏的（未隐藏的）
    ranges: list[tuple[int, int]] = field(default_factory=list)      # [start, end) 闭开区间


def classify_row(role: str, content: Any) -> str | None:
    role_s = str(role or "")
    text = str(content or "")
    if role_s == "assistant" and text.lstrip().startswith(GATEWAY_ERROR_PREFIX):
        return "gateway_error"
    if role_s == "user" and is_internal_nudge_text(text):
        return "internal_nudge"
    return None


def _read_rows_ro(db_path: Path, scope: str) -> list[tuple[int, str, str]]:
    uri = "file:" + str(db_path).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        cur = conn.execute(
            "SELECT id, role, content FROM history WHERE scope = ? ORDER BY id ASC",
            (scope,),
        )
        return [(int(r[0]), str(r[1]), str(r[2] or "")) for r in cur.fetchall()]
    finally:
        conn.close()


def _indices_to_ranges(indices: list[int]) -> list[tuple[int, int]]:
    if not indices:
        return []
    uniq = sorted(set(indices))
    out: list[tuple[int, int]] = []
    start = prev = uniq[0]
    for i in uniq[1:]:
        if i == prev + 1:
            prev = i
        else:
            out.append((start, prev + 1))
            start = prev = i
    out.append((start, prev + 1))
    return out


def plan_session_cleanup(data_dir: str | Path, session_id: str, db_path: str | Path) -> SessionCleanupPlan:
    from yoai.conversation_actions import ConversationActions

    actions = ConversationActions(data_dir)
    rows = _read_rows_ro(Path(db_path), session_id)
    total = len(rows)
    hidden = actions.hidden_indices(session_id, total)
    plan = SessionCleanupPlan(
        session_id=session_id,
        db_path=str(db_path),
        total_rows=total,
        already_hidden=sorted(i for i in hidden if 0 <= i < total),
    )
    new_indices: list[int] = []
    for idx, (_row_id, role, content) in enumerate(rows):
        reason = classify_row(role, content)
        if reason is None:
            continue
        if idx in hidden:
            continue
        new_indices.append(idx)
        plan.target_rows.append({
            "index": idx,
            "role": role,
            "reason": reason,
            "preview": content.strip().replace("\n", " ")[:140],
        })
    plan.ranges = _indices_to_ranges(new_indices)
    return plan


def plan_cleanup(data_dir: str | Path, session_ids: list[str] | None = None) -> list[SessionCleanupPlan]:
    root = Path(data_dir).expanduser().resolve()
    hist_dir = root / "sessions" / "history"
    wanted = set(session_ids or [])
    plans: list[SessionCleanupPlan] = []
    if not hist_dir.is_dir():
        return plans
    for db in sorted(hist_dir.glob("*.db")):
        sid = db.stem
        if sid == "memory" or (wanted and sid not in wanted):
            continue
        try:
            plans.append(plan_session_cleanup(root, sid, db))
        except Exception as exc:  # noqa: BLE001
            p = SessionCleanupPlan(session_id=sid, db_path=str(db))
            p.target_rows.append({"error": str(exc)})
            plans.append(p)
    return plans


def apply_cleanup(plans: list[SessionCleanupPlan], data_dir: str | Path) -> dict[str, Any]:
    """备份 `conversation_actions.jsonl` 后写入隐藏区间，并复核 `ConversationMemory.history()`。"""
    from yoai.conversation_actions import ConversationActions, ConversationMemory
    from yai_core.memory.sqlite_store import SqliteStore

    root = Path(data_dir).expanduser().resolve()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = root / "backups" / f"history_cleanup_{ts}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    src_actions_file = root / "conversation_actions.jsonl"
    had_file = src_actions_file.exists()
    if had_file:
        shutil.copy2(src_actions_file, backup_dir / "conversation_actions.jsonl")
    (backup_dir / "manifest.json").write_text(
        json.dumps({"had_actions_file": had_file, "created_at": ts}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    actions = ConversationActions(root)
    hidden_count = 0
    for plan in plans:
        if not plan.ranges:
            continue
        for start, end in plan.ranges:
            actions.add(
                session_id=plan.session_id, kind="retract",
                hide_from=start, hide_until=end,
                note="context_cleanup: hide gateway error / internal nudge",
            )
            hidden_count += (end - start)

    # 复核：每个有改动的会话实例化 ConversationMemory，确认目标索引都不在可见视图里
    verified: dict[str, int] = {}
    for plan in plans:
        if not plan.ranges:
            continue
        store = SqliteStore(plan.db_path, scope=plan.session_id)
        try:
            mem = ConversationMemory(store, actions, plan.session_id)
            visible_indices = {i for i, _ in mem.history_with_indices()}
            target_idx = {r["index"] for r in plan.target_rows}
            leaked = target_idx & visible_indices
            if leaked:
                raise RuntimeError(f"会话 {plan.session_id} 仍有 {len(leaked)} 条目标未被隐藏：{sorted(leaked)[:5]}")
            verified[plan.session_id] = len(mem.history())
        finally:
            close = getattr(store, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass

    return {
        "backup_dir": str(backup_dir),
        "changed_sessions": len(verified),
        "newly_hidden_rows": hidden_count,
        "visible_rows_after": verified,
    }


def restore_cleanup(data_dir: str | Path, backup_dir: str | Path) -> dict[str, Any]:
    root = Path(data_dir).expanduser().resolve()
    bdir = Path(backup_dir).expanduser().resolve()
    manifest_file = bdir / "manifest.json"
    if not manifest_file.is_file():
        raise FileNotFoundError(f"找不到备份清单：{manifest_file}")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    target = root / "conversation_actions.jsonl"
    if manifest.get("had_actions_file"):
        shutil.copy2(bdir / "conversation_actions.jsonl", target)
        action = "restored"
    else:
        if target.exists():
            target.unlink()
        action = "removed_new_file"
    return {"restore_action": action, "backup_dir": str(bdir)}


def default_data_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "com.yoai.desktop" / "data"
    return Path.home() / ".yoai" / "data"
