"""YoAi 原生传信桥 — 文件信箱（零外部依赖）。

设计思路：只借「发信 / 取信 / 状态 / 回信」四个原语，协议与存储都归 YoAi 自己，
不引入第三方守护进程、不绑定任何外部 Agent 项目。

数据布局（root = <data_dir>/bridge）：
    <root>/<agent_id>/<letter_id>.json   每封信一个文件，原子写（tmp + os.replace）

信件字段：
    id / text / sender / created_at
    state: pending（待取） → pulled（已取） → replied（已回）
    reply / replied_at
    delivered_to_chat: 回信是否已送回 YoAi 会话（防重复投递）

并发约定：取信（MCP 子进程）与回信领取（runtime）可能同时发生，写操作用
进程内锁 + 原子替换；领取回信时用 (reply 非空 且 delivered_to_chat=false)
作为唯一判据，确保一封回信只送回一次。
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_TEXT = 20000
MAX_LETTERS = 200
MAX_FILES = 10
_LOCK = threading.RLock()


class MailboxError(ValueError):
    """信箱操作失败（信件不存在、已回复、编号非法等）。"""


def _normalize_files(files: Any) -> list[dict[str, str]]:
    """把附件列表规范成 [{path, name}]；支持字符串路径或 {path,name} 对象。"""
    if not files:
        return []
    if not isinstance(files, (list, tuple)):
        raise MailboxError("files 必须是文件路径列表")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in files:
        if isinstance(item, str):
            path = item.strip()
            name = ""
        elif isinstance(item, dict):
            path = str(item.get("path") or "").strip()
            name = str(item.get("name") or "").strip()
        else:
            raise MailboxError("文件项必须是路径字符串或 {path, name} 对象")
        if not path:
            raise MailboxError("文件路径不能为空")
        if path in seen:
            continue
        seen.add(path)
        out.append({"path": path, "name": name or os.path.basename(path) or path})
        if len(out) > MAX_FILES:
            raise MailboxError(f"一次最多附带 {MAX_FILES} 个文件")
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_agent_id(agent_id: str) -> str:
    cleaned = str(agent_id or "").strip()
    if not cleaned or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in cleaned):
        raise MailboxError("信箱编号非法")
    return cleaned


def _safe_letter_id(letter_id: str) -> str:
    cleaned = str(letter_id or "").strip()
    if not cleaned or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_" for ch in cleaned):
        raise MailboxError("信件编号非法")
    return cleaned


class Mailbox:
    """单个 data_dir 下所有智能体信箱的门面。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def agent_dir(self, agent_id: str) -> Path:
        return self.root / _safe_agent_id(agent_id)

    # ---- 内部读写 ----
    @staticmethod
    def _write(path: Path, rec: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".yoai-mail-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(rec, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _files(self, agent_id: str) -> list[Path]:
        directory = self.agent_dir(agent_id)
        if not directory.is_dir():
            return []
        return sorted(p for p in directory.glob("*.json") if p.is_file())

    def _find(self, agent_id: str, letter_id: str) -> Path:
        lid = _safe_letter_id(letter_id)
        path = self.agent_dir(agent_id) / f"{lid}.json"
        if not path.is_file():
            raise MailboxError("信件不存在")
        return path

    def _prune(self, directory: Path) -> None:
        files = sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime)
        excess = len(files) - MAX_LETTERS
        for old in files[:max(0, excess)]:
            rec = self._read(old)
            if rec is None or rec.get("state") in ("replied", "cancelled") or rec.get("delivered_to_chat"):
                try:
                    old.unlink()
                except OSError:
                    pass

    # ---- 发信 / 取信 / 回信 ----
    def post(self, agent_id: str, text: str, *, sender: str = "YoAi 用户",
             files: list[Any] | None = None) -> dict[str, Any]:
        content = str(text or "").strip()
        if not content:
            raise MailboxError("信件内容不能为空")
        if len(content) > MAX_TEXT:
            raise MailboxError(f"信件过长（最多 {MAX_TEXT} 字）")
        normalized = _normalize_files(files)
        aid = _safe_agent_id(agent_id)
        with _LOCK:
            directory = self.agent_dir(aid)
            directory.mkdir(parents=True, exist_ok=True)
            rec = {
                "id": "m_" + uuid.uuid4().hex[:12],
                "text": content,
                "sender": sender,
                "created_at": _now(),
                "state": "pending",
                "pulled_at": "",
                "files": normalized,
                "reply": "",
                "reply_files": [],
                "replied_at": "",
                "delivered_to_chat": False,
            }
            self._write(directory / f"{rec['id']}.json", rec)
            self._prune(directory)
        return rec

    def pull(self, agent_id: str) -> list[dict[str, Any]]:
        """取走所有待取信件（pending → pulled），返回给外部 Agent 阅读。"""
        aid = _safe_agent_id(agent_id)
        out: list[dict[str, Any]] = []
        with _LOCK:
            for path in self._files(aid):
                rec = self._read(path)
                if rec is None or rec.get("state") != "pending":
                    continue
                rec["state"] = "pulled"
                rec["pulled_at"] = _now()
                self._write(path, rec)
                out.append({
                    "id": rec.get("id", path.stem),
                    "text": str(rec.get("text") or ""),
                    "sender": str(rec.get("sender") or ""),
                    "created_at": str(rec.get("created_at") or ""),
                    "files": list(rec.get("files") or []),
                })
        return out

    def reply(self, agent_id: str, letter_id: str, text: str, *,
              files: list[Any] | None = None) -> dict[str, Any]:
        content = str(text or "").strip()
        if not content:
            raise MailboxError("回信内容不能为空")
        if len(content) > MAX_TEXT:
            raise MailboxError(f"回信过长（最多 {MAX_TEXT} 字）")
        normalized = _normalize_files(files)
        aid = _safe_agent_id(agent_id)
        with _LOCK:
            path = self._find(aid, letter_id)
            rec = self._read(path)
            if rec is None:
                raise MailboxError("信件内容已损坏")
            if rec.get("state") == "cancelled":
                raise MailboxError("这封信已被取消，不能再回复")
            if rec.get("state") == "replied" and rec.get("reply"):
                raise MailboxError("这封信已经回复过了")
            rec["state"] = "replied"
            rec["reply"] = content
            rec["reply_files"] = normalized
            rec["replied_at"] = _now()
            rec["delivered_to_chat"] = False
            self._write(path, rec)
        return rec

    def cancel(self, agent_id: str, letter_id: str) -> bool:
        """取消一封尚未送达回信的信；已被取走的信仍标记取消，后续回信会被拒绝。"""
        aid = _safe_agent_id(agent_id)
        with _LOCK:
            try:
                path = self._find(aid, letter_id)
            except MailboxError:
                return False
            rec = self._read(path)
            if rec is None or rec.get("delivered_to_chat") or rec.get("reply"):
                return False
            if rec.get("state") == "cancelled":
                return True
            rec["state"] = "cancelled"
            rec["cancelled_at"] = _now()
            self._write(path, rec)
            return True

    def get(self, agent_id: str, letter_id: str) -> dict[str, Any] | None:
        aid = _safe_agent_id(agent_id)
        with _LOCK:
            try:
                path = self._find(aid, letter_id)
            except MailboxError:
                return None
            return self._read(path)

    # ---- YoAi 侧：等回信 / 领取迟到回信 ----
    def wait_reply_record(self, agent_id: str, letter_id: str, timeout_s: float,
                          poll_s: float = 0.2) -> dict[str, Any] | None:
        """阻塞等待某封信的回信，返回 {text, files, letter_id}；超时或取消返回 None。"""
        aid = _safe_agent_id(agent_id)
        path = self.agent_dir(aid) / f"{_safe_letter_id(letter_id)}.json"
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
            with _LOCK:
                rec = self._read(path)
                if rec and rec.get("state") == "cancelled":
                    return None
                if rec and rec.get("reply") and not rec.get("delivered_to_chat"):
                    rec["delivered_to_chat"] = True
                    self._write(path, rec)
                    return {
                        "text": str(rec.get("reply") or ""),
                        "files": list(rec.get("reply_files") or []),
                        "letter_id": str(rec.get("id") or letter_id),
                    }
            if time.monotonic() >= deadline:
                return None
            time.sleep(min(poll_s, max(0.02, deadline - time.monotonic())))

    def wait_reply(self, agent_id: str, letter_id: str, timeout_s: float,
                   poll_s: float = 0.2) -> str | None:
        """兼容旧调用：只返回回信正文；超时返回 None（信件保留，回信到了仍可被领取）。"""
        rec = self.wait_reply_record(agent_id, letter_id, timeout_s, poll_s=poll_s)
        return str(rec.get("text") or "") if rec else None

    def claim_replies(self) -> list[dict[str, Any]]:
        """领取所有尚未送回 YoAi 会话的回信（含超时后才到的迟到回信）。"""
        claimed: list[dict[str, Any]] = []
        if not self.root.is_dir():
            return claimed
        with _LOCK:
            for agent_dir in sorted(self.root.iterdir()):
                if not agent_dir.is_dir():
                    continue
                aid = agent_dir.name
                for path in sorted(agent_dir.glob("*.json")):
                    rec = self._read(path)
                    if not rec or not rec.get("reply") or rec.get("delivered_to_chat"):
                        continue
                    rec["delivered_to_chat"] = True
                    self._write(path, rec)
                    claimed.append({
                        "agent_id": aid,
                        "letter_id": str(rec.get("id") or path.stem),
                        "text": str(rec.get("reply") or ""),
                        "files": list(rec.get("reply_files") or []),
                        "created_at": str(rec.get("created_at") or ""),
                        "replied_at": str(rec.get("replied_at") or ""),
                    })
        claimed.sort(key=lambda item: item.get("replied_at", ""))
        return claimed

    def pending_count(self, agent_id: str) -> int:
        count = 0
        with _LOCK:
            for path in self._files(agent_id):
                rec = self._read(path)
                if rec and rec.get("state") == "pending":
                    count += 1
        return count

    def remove_agent(self, agent_id: str) -> None:
        try:
            directory = self.agent_dir(agent_id)
        except MailboxError:
            return
        shutil.rmtree(directory, ignore_errors=True)