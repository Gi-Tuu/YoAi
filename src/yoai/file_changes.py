"""Agent 文件操作记录：产物（新建）+ 改动（修改），带行级 diff。

设计（2026-11-25 所有者拍板接入产品）：
- 智能体读写文件后，用户要能像主流 IDE Agent 一样看到"N 个文件已修改"、
  逐文件 +X/-Y，点开展示行级 diff；新建文件登记为"产物"可预览/下载。
- 这是产品侧能力，内核零改动：在 YoAi 的 proj_* 工具 handler 旁边记录，
  落盘 <data_dir>/file_changes.jsonl，按会话/项目可查。

记录内容：
- 每条 = 一次写操作（create/patch），含 before/after 全文（用于行级 diff 和预览）、
  added/removed 行数、时间、session_id、project_id。
- 存储上限（默认 200 条）防止源码全文无限膨胀；超出裁剪最旧。
"""

from __future__ import annotations

import difflib
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()
MAX_RECORDS = 200


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def line_diff(before: str, after: str) -> tuple[int, int, list[dict[str, Any]]]:
    """行级 diff：返回 (added, removed, operations)。

    operations 每项 {kind: context|add|remove, text, old_line?, new_line?}，
    前端按顺序渲染即可（绿色 + / 红色 -）。用 SequenceMatcher 逐行比对。
    """
    old = before.splitlines()
    new = after.splitlines()
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    ops: list[dict[str, Any]] = []
    added = removed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                ops.append({"kind": "context", "text": old[i1 + k],
                            "old_line": i1 + k + 1, "new_line": j1 + k + 1})
        elif tag in ("replace", "delete"):
            for k in range(i1, i2):
                removed += 1
                ops.append({"kind": "remove", "text": old[k], "old_line": k + 1})
        if tag in ("replace", "insert"):
            for k in range(j1, j2):
                added += 1
                ops.append({"kind": "add", "text": new[k], "new_line": k + 1})
    return added, removed, ops


class FileChangeStore:
    """文件操作记录：追加 + 按会话查询 + 裁剪。纯标准库，可单测。"""

    def __init__(self, data_dir: str | Path, max_records: int = MAX_RECORDS) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "file_changes.jsonl"
        self.max_records = max(1, int(max_records))
        # 记录列表缓存（带文件签名校验）：append 后直接回填缓存，避免每次 snapshot 重解析几十 MB 全文 JSONL
        self._records_cache: tuple[tuple[int, int], list[dict[str, Any]]] | None = None

    def _sig(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (int(st.st_mtime_ns), int(st.st_size))

    def append(
        self, *, session_id: str, project_id: str, path: str, action: str,
        before: str = "", after: str = "", run_id: str = "", reverts: str = "",
    ) -> dict[str, Any]:
        """记录一次写操作。action: create | patch | patch_text | revert(reverts=被撤销记录 id)。"""
        added, removed, ops = line_diff(before, after)
        rec: dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "at": _now(),
            "session_id": str(session_id),
            "project_id": str(project_id),
            "run_id": str(run_id),
            "path": str(path),
            "action": str(action),
            "added": added,
            "removed": removed,
            "before": before,
            "after": after,
            "diff": ops,
            "reverts": str(reverts),
        }
        with _LOCK:
            records = self._load_unlocked()
            before_len = len(records)
            records.append(rec)
            # 裁剪：保留最近 max_records 条
            records = records[-self.max_records:]
            if before_len < self.max_records:
                # 未超上限：纯追加单行（不整文件重写，不重写已有 diff 文本）
                line = json.dumps(rec, ensure_ascii=False) + "\n"
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
                    fh.flush()
                    os.fsync(fh.fileno())
                sig = self._sig()
                if sig is not None:
                    self._records_cache = (sig, list(records))
            else:
                fd, tmp = tempfile.mkstemp(dir=str(self.data_dir), prefix=".changes-", suffix=".tmp")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp, self.path)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                sig = self._sig()
                if sig is not None:
                    self._records_cache = (sig, list(records))
                else:
                    self._records_cache = None
        return rec

    def _load_unlocked(self) -> list[dict[str, Any]]:
        sig = self._sig()
        if sig is None:
            return []
        # 外层 list 拷贝返回，防止调用方 append/切片改到缓存列表本身（元素只读）
        if self._records_cache is not None and self._records_cache[0] == sig:
            return list(self._records_cache[1])
        out: list[dict[str, Any]] = []
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    d = json.loads(line)
                    if isinstance(d, dict):
                        out.append(d)
                except (ValueError, TypeError):
                    continue
        except OSError:
            return []
        if self._sig() == sig:
            self._records_cache = (sig, out)
        return list(out)

    def load(self, *, session_id: str = "", project_id: str = "") -> list[dict[str, Any]]:
        """查询记录（可按会话/项目过滤），新的在前。"""
        with _LOCK:
            records = self._load_unlocked()
        if session_id:
            records = [r for r in records if r.get("session_id") == session_id]
        if project_id:
            records = [r for r in records if r.get("project_id") == project_id]
        return list(reversed(records))

    def apply_revert(self, record: dict[str, Any], root: str | Path,
                     *, run_id: str = "") -> dict[str, Any]:
        """按一条改动记录撤销：校验当前内容 == after，再恢复 before（create 则删除文件），
        并追加 revert 记录（reverts=record.id）。root 为该记录路径的相对根。
        返回 {ok, ...}：ok 时含 revert_id/path；失败含 error（不写盘）。"""
        from yoai.project import ProjectError, resolve_in_project
        change_id = str(record.get("id", ""))
        rel = str(record.get("path", ""))
        action = str(record.get("action", ""))
        if action not in ("create", "patch", "patch_text"):
            return {"ok": False, "error": f"记录不可撤销（action={action or '未知'}）：{rel}"}
        try:
            target = resolve_in_project(Path(root), rel)
        except ProjectError as exc:
            return {"ok": False, "error": str(exc)}
        if not target.is_file():
            return {"ok": False, "error": f"文件不存在，无法撤销：{rel}"}
        try:
            current = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return {"ok": False, "error": f"读取当前文件失败：{exc}"}
        if current != str(record.get("after", "")):
            return {"ok": False, "error": "文件在改动后已被修改，拒绝撤销以免覆盖新内容"}
        try:
            if action == "create":
                target.unlink()
            else:
                target.write_text(str(record.get("before", "")), encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": f"写入撤销结果失败：{exc}"}
        rec = self.append(session_id=str(record.get("session_id", "")),
                          project_id=str(record.get("project_id", "")),
                          run_id=str(run_id or record.get("run_id", "")),
                          path=rel, action="revert",
                          before=str(record.get("after", "")),
                          after=str(record.get("before", "")),
                          reverts=change_id)
        return {"ok": True, "change_id": change_id, "revert_id": rec["id"],
                "path": rel, "record": rec}

    def summary(self, *, session_id: str = "", project_id: str = "") -> dict[str, Any]:
        """汇总：产物（create）与改动（patch/patch_text），供 snapshot 推送。
        已被 revert 记录撤销的改动不再展示（撤销事件本身也不展示）。"""
        records = self.load(session_id=session_id, project_id=project_id)
        reverted_ids = {str(r.get("reverts", "")) for r in records
                        if r.get("action") == "revert" and r.get("reverts")}
        artifacts = [r for r in records if r.get("action") == "create"
                     and str(r.get("id", "")) not in reverted_ids]
        changes = [r for r in records if r.get("action") in ("patch", "patch_text")
                   and str(r.get("id", "")) not in reverted_ids]
        return {
            "artifacts": [self._public(r) for r in artifacts],
            "changes": [self._public(r) for r in changes],
        }

    @staticmethod
    def _public(rec: dict[str, Any]) -> dict[str, Any]:
        """对外字段：diff 保留供展开；产物(create)带 after 全文供下载/预览，
        改动(patch)不带全文（snapshot 体积考虑，diff 已够展示）。"""
        out = {
            k: rec.get(k) for k in
            ("id", "at", "path", "action", "added", "removed", "diff",
             "session_id", "project_id", "run_id", "reverts")
        }
        if rec.get("action") == "create":
            out["after"] = rec.get("after", "")
        return out

    def clear(self) -> None:
        with _LOCK:
            self._records_cache = None
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
