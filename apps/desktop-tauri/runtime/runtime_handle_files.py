"""Desktop runtime 文件、附件、消息编辑与分享导出命令。

由 ``yoai_runtime.py`` 的命令分发器按协议域拆出；保持不变的行为语义。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

from protocol import (
    PROTOCOL_VERSION, Seq, approval_recorded, approval_request, archive_state,
    search_results, attachment_ready, boundary_state, browser_opened, chat_ack, chat_msg, chat_msg_updated, chat_state,
    encode, error, event, evidence_recorded, file_changed, file_content, file_tree, final,
    evolution_report, feedback_recorded, mcp_ack, mcp_config, mcp_state,
    message_updated, model_config, model_config_ack, model_fingerprint_event,
    search_config, search_config_ack,
    permission_state, ready, rsi_meta_ack, rsi_meta_state,
    rsi_promoted, rsi_rolled_back, rsi_triggered, rsi_validated, share_exported,
    skill_ack, skill_config, skill_ct_result, skill_market_state, skill_state,
    snapshot, status,
    trial_report, trial_state, usage_state,
)
from runtime_helpers import (
    _HIGH_RISK_TOOLS,
    _append_run_usage,
    _claim_guard_enabled,
    _first_line,
    _gate_blocked_tools,
    _log,
    _task_timeout_s,
    _usage_snapshot,
    runtime_claim_guard_enabled,
    runtime_data_dir,
    runtime_task_timeout_s,
    search_local,
)


class RuntimeHandleFilesMixin:
    async def _handle_files_commands(self, cmd: dict[str, Any], typ: str,
                           task_id: str, run_id: str) -> bool | None:
        """文件、附件、消息编辑与分享导出命令。返回 None 表示不属于本组。"""
        if typ in ("file.preview_data", "file.open_preview"):
            # 前端渲染预览专用只读接口：带 ticket 独立回包不污染其他面板状态。
            # file.preview_data 读取白名单文本/图片内容；file.open_preview 用系统默认浏览器打开安全预览文件。
            ticket = str(cmd.get("ticket", ""))
            raw_path = str(cmd.get("path", "") or "").strip()
            reply: dict[str, Any] = {"v": PROTOCOL_VERSION, "type": typ, "ticket": ticket,
                                     "path": raw_path, "ok": False}
            try:
                p = Path(raw_path).expanduser()
                if not p.is_absolute():
                    root, _ = self._file_root()
                    p = Path(root) / raw_path
                target = p.resolve()
                ext = target.suffix.lower()
                if not target.is_file():
                    reply["error"] = "文件不存在或已被移动"
                elif typ == "file.open_preview":
                    if ext not in (".html", ".htm", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"):
                        reply["error"] = "该后缀不支持直接浏览器预览"
                    else:
                        if sys.platform.startswith("win"):
                            os.startfile(str(target))  # type: ignore[attr-defined]
                        else:
                            import subprocess as _sp
                            _sp.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)],
                                      stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
                        reply["ok"] = True
                else:
                    _TEXT_EXTS = {".html", ".htm", ".svg", ".md", ".markdown", ".txt", ".css", ".js", ".mjs",
                                  ".ts", ".tsx", ".jsx", ".py", ".json", ".vue", ".xml", ".yaml", ".yml"}
                    _IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
                    if ext in _IMG_EXTS and target.stat().st_size <= 6 * 1024 * 1024:
                        import base64
                        mime = "image/jpeg" if ext in (".jpg", ".jpeg") else f"image/{ext.lstrip('.')}"
                        reply["ok"] = True
                        reply["data_url"] = f"data:{mime};base64," + base64.b64encode(target.read_bytes()).decode("ascii")
                        reply["mtime"] = target.stat().st_mtime
                    elif ext in _TEXT_EXTS and target.stat().st_size <= 1024 * 1024:
                        raw = target.read_bytes()[:400_000]
                        reply["ok"] = True
                        reply["content"] = raw.decode("utf-8", errors="replace")
                        reply["mtime"] = target.stat().st_mtime
                    elif ext in _IMG_EXTS or ext in _TEXT_EXTS:
                        reply["error"] = "文件过大，请点「浏览器打开」查看完整内容"
                    else:
                        reply["error"] = f"暂不支持该文件类型的内嵌预览（{ext or '无后缀'}）"
            except Exception as exc:  # noqa: BLE001
                reply["error"] = f"预览失败：{exc}"
            await self.send(reply)
            return True
        if typ == "file.revert":
            # UI 撤销按钮：按 change_id 撤销一条文件改动（与模型工具 revert_file_change 同一
            # store.apply_revert 逻辑：内容核对 → 恢复/删除 → revert 记录 → 推 file.changed）。
            change_id = str(cmd.get("change_id", ""))
            if self.file_changes is None or not change_id:
                await self.send(error("file", "缺少改动记录或文件改动存储不可用。"))
            else:
                record = next((r for r in self.file_changes.load()
                               if str(r.get("id", "")) == change_id), None)
                if record is None:
                    await self.send(error("file", "改动记录不存在（可能已被清理）。"))
                else:
                    roots: list[Any] = []
                    try:
                        roots.append(self._file_root()[0])
                    except Exception:  # noqa: BLE001
                        pass
                    ws = (runtime_data_dir() / "workspace").resolve()
                    if ws not in roots:
                        roots.append(ws)
                    result: dict[str, Any] = {"ok": False, "error": "撤销失败"}
                    for cand_root in roots:
                        result = self.file_changes.apply_revert(record, cand_root)
                        if result.get("ok"):
                            break
                    if result.get("ok"):
                        await self.send(file_changed(
                            "revert", "revert", self.seq.for_run("revert", "revert"),
                            record=self.file_changes._public(result["record"])))
                        await self._push_snapshot()
                    else:
                        await self.send(error("file", str(result.get("error", "撤销失败"))))
        elif typ in ("fs.list", "fs.read"):
            # 右侧「查看文件」面板：只读，路径限制在当前项目根 / 工作区内。
            from yoai.project import ProjectError, resolve_in_project
            rel = str(cmd.get("path", ""))
            try:
                if "project_id" in cmd:
                    project = self.projects.get(str(cmd["project_id"])) if self.projects else None
                    if project is None:
                        raise ProjectError("项目不存在或已移除")
                    root, label = Path(project.path).resolve(), project.name
                else:
                    root, label = self._file_root()
                target = resolve_in_project(root, rel)
                if typ == "fs.list":
                    if not target.is_dir():
                        raise ProjectError(f"不是目录：{rel}")
                    children = sorted(target.iterdir(),
                                      key=lambda p: (not p.is_dir(), p.name.lower()))
                    entries = [
                        {"name": c.name,
                         "path": c.relative_to(root).as_posix(),
                         "is_dir": c.is_dir()}
                        for c in children[:500]
                    ]
                    reply = file_tree(root=str(root), label=label, path=rel, entries=entries)
                else:
                    if not target.is_file():
                        raise ProjectError(f"不是文件：{rel}")
                    limit = 200_000
                    with target.open("rb") as handle:
                        raw = handle.read(limit + 1)
                    truncated = len(raw) > limit
                    reply = file_content(
                        root=str(root), path=rel,
                        content=raw[:limit].decode("utf-8", errors="replace"),
                        size=target.stat().st_size, truncated=truncated)
            except (ProjectError, OSError) as exc:
                reply = error("file", str(exc))
            if "project_id" in cmd:
                # 独立的回包避免污染当前会话文件树和全局搜索。
                reply = {"type": "project.file", "v": PROTOCOL_VERSION,
                         "project_id": cmd["project_id"], "ticket": cmd.get("ticket"), "result": reply}
            await self.send(reply)
        elif typ == "attachment.resolve":
            # 历史消息文本里未存本地路径时，按文件名在本地附件目录找回已落盘的附件文件（只读、不外传）。
            ticket = str(cmd.get("ticket", ""))
            raw_names = cmd.get("names")
            names = raw_names if isinstance(raw_names, list) else []
            paths: list[str | None] = []
            root_dir = self.attachments or runtime_data_dir() / "attachments"
            try:
                candidates = [p for p in root_dir.glob("*/*") if p.is_file()] if root_dir.is_dir() else []
                candidates += [p for p in root_dir.glob("*") if p.is_file()] if root_dir.is_dir() else []
            except OSError:
                candidates = []
            for raw_name in names[:16]:
                name = str(raw_name or "")
                found: str | None = None
                if name and name not in (".", "..") and len(name) <= 230 and "/" not in name and "\\" not in name:
                    matches = [p for p in candidates if p.name == name or p.name.endswith("_" + name)]
                    if matches:
                        matches.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0)
                        found = str(matches[-1])
                paths.append(found)
            await self.send({"type": "attachment.resolved", "v": PROTOCOL_VERSION,
                             "ticket": ticket, "ok": True, "paths": paths})
            return True
        elif typ in ("attachment.prepare", "attachment.remove"):
            # 附件只登记到本地附件目录，不自动执行、不外传；文本类抽取进任务上下文。
            import shutil
            import uuid
            sid = self._session_id() or "shared"
            base = (self.attachments or runtime_data_dir() / "attachments") / sid
            base.mkdir(parents=True, exist_ok=True)
            if typ == "attachment.remove":
                rid = str(cmd.get("id", ""))
                for candidate in base.glob(f"{rid}_*"):
                    try:
                        candidate.unlink()
                    except OSError:
                        pass
                await self._push_snapshot()
                return True
            ticket = str(cmd.get("ticket", ""))
            try:
                limit = 10 * 1024 * 1024
                rid = uuid.uuid4().hex[:10]
                if "payload" in cmd:
                    # WebView2 提供文件字节，不暴露拖入文件的宿主路径。
                    import base64
                    name = str(cmd.get("name", ""))
                    payload = cmd["payload"]
                    if (not name or name in (".", "..") or len(name) > 230
                            or any(c in '/\\:*?"<>|' or ord(c) < 32 for c in name)):
                        raise ValueError("文件名无效")
                    if not isinstance(payload, str) or len(payload) > ((limit + 2) // 3) * 4:
                        raise ValueError("附件超过 10MB 上限")
                    data = base64.b64decode(payload, validate=True)
                    size = len(data)
                    if size > limit:
                        raise ValueError("附件超过 10MB 上限")
                    source = Path(name)
                    target = base / f"{rid}_{name}"
                    with target.open("xb") as out:
                        out.write(data)
                else:
                    raw_path = str(cmd.get("path", "")).strip()
                    if raw_path.lower().startswith("file://") or not raw_path:
                        raise ValueError("附件只接受本地文件路径")
                    if "workspace" in cmd:
                        from yoai.project import resolve_in_project
                        root, _ = self._file_root()
                        if cmd["workspace"] != str(root):
                            raise ValueError("工作区已切换，请刷新目录后重新添加")
                        source = resolve_in_project(root, raw_path)
                    else:
                        source = Path(raw_path).expanduser()
                    if not source.is_file():
                        raise ValueError("附件路径不是文件")
                    size = source.stat().st_size
                    if size > limit:
                        raise ValueError("附件超过 10MB 上限")
                    target = base / f"{rid}_{source.name}"
                    shutil.copyfile(source, target)
                text_ext = {".txt", ".md", ".py", ".js", ".ts", ".tsx", ".json", ".csv",
                            ".html", ".css", ".yml", ".yaml", ".toml", ".log"}
                text = ""
                truncated = False
                if source.suffix.lower() in text_ext:
                    with target.open("rb") as handle:
                        raw = handle.read(200_001)
                    truncated = len(raw) > 200_000
                    text = raw[:200_000].decode("utf-8", errors="replace")
                reply = attachment_ready(item={
                    "id": rid, "name": source.name, "size": size,
                    "path": str(target), "content": text, "truncated": truncated,
                })
            except (OSError, ValueError) as exc:
                reply = error("file", f"附件登记失败：{exc}")
            if ticket:
                reply["ticket"] = ticket
            await self.send(reply)
        elif typ in ("message.retract", "message.edit", "task.regenerate"):
            # 软删除 + 分支：隐藏 Core 历史的一段区间，原始记录仍留 SQLite 可审计。
            from yoai.conversation_actions import content_hash
            sid = self._session_id()
            memory = getattr(getattr(self.agent, "core", None), "memory", None)
            if self.actions is None or memory is None:
                await self.send(error("message", "消息动作尚未初始化"))
                return True
            full = (memory.history_full() if hasattr(memory, "history_full")
                    else list(memory.history()))
            index = int(cmd.get("index", -1))
            if index < 0:
                # 新任务还没进历史时用 -1：按内容找最后一条匹配消息。
                needle = str(cmd.get("input", "")).strip()
                roles = ("assistant",) if typ == "task.regenerate" else ("user",)
                matches = [i for i, m in enumerate(full)
                           if getattr(m, "role", "") in roles
                           and (not needle or needle == str(getattr(m, "content", "")))]
                index = matches[-1] if matches else -1
            if index < 0 or index >= len(full):
                await self.send(error("message", "消息序号无效"))
                return True
            text = str(cmd.get("input", "") or getattr(full[index], "content", ""))
            branch_mode = typ != "message.retract" and bool(cmd.get("branch"))
            if typ == "message.retract":
                end = index + 1
                for j in range(index + 1, len(full)):
                    if getattr(full[j], "role", "") == "user":
                        break
                    end = j + 1
                self.actions.add(session_id=sid, kind="retract", hide_from=index,
                                 hide_until=end, text_hash=content_hash(text))
                await self._push_snapshot()
                await self.send(message_updated(kind="retract", index=index))
                return True
            if branch_mode:
                # 分出新分支重跑：原会话完全不动，历史分支在新会话里独立推进
                if self.sessions is None or not hasattr(self.sessions, "fork"):
                    await self.send(error("protocol", "当前不支持会话分叉"))
                    return True
                if typ == "message.edit":
                    if not str(cmd.get("input", "")).strip():
                        await self.send(error("message", "编辑后的内容不能为空"))
                        return True
                    upto = index
                    rerun_text = str(cmd.get("input", ""))
                else:
                    # 重新生成：找到触发该回答的最近一条 user，把它留在分叉点之后重跑，避免重复 user
                    u_idx = next((j for j in range(index - 1, -1, -1)
                                  if getattr(full[j], "role", "") == "user"), -1)
                    if u_idx >= 0:
                        upto = u_idx
                        rerun_text = str(getattr(full[u_idx], "content", "") or "")
                    else:
                        upto = index
                        rerun_text = str(cmd.get("input", "") or text)
                cur_name = str(getattr(self.sessions.current, "name", "") or "会话")
                task_id = str(cmd.get("task_id", "")) or f"t{index}"
                run_id = str(cmd.get("run_id", "")) or f"r{index}"
                try:
                    await self.sessions.fork(sid, upto, name=f"{cur_name} · 分支", switch=True)
                except ValueError as exc:
                    await self.send(error("message", str(exc)))
                    return True
                self.agent = self.sessions.current_agent()
                if hasattr(self, "_sync_permission_for_session"):
                    self._sync_permission_for_session(self.agent)
                await self._push_snapshot()
                if hasattr(self, "_push_permission_state"):
                    await self._push_permission_state()
                await self.start_task(task_id, run_id, rerun_text)
                return True
            task_id = str(cmd.get("task_id", "")) or f"t{index}"
            run_id = str(cmd.get("run_id", "")) or f"r{index}"
            if typ == "message.edit":
                if not str(cmd.get("input", "")).strip():
                    await self.send(error("message", "编辑后的内容不能为空"))
                    return True
                self.actions.add(session_id=sid, kind="edit", hide_from=index,
                                 hide_until=len(full),
                                 text_hash=content_hash(str(cmd.get("input", ""))))
            else:
                self.actions.add(session_id=sid, kind="regenerate", hide_from=index,
                                 hide_until=len(full), text_hash=content_hash(text))
            await self._push_snapshot()
            await self.send(message_updated(
                kind="edit" if typ == "message.edit" else "regenerate", index=index))
            await self.start_task(task_id, run_id, text)
        elif typ == "share.export":
            path = Path(str(cmd.get("path", "")).strip()).expanduser()
            content = str(cmd.get("content", ""))
            count = int(cmd.get("count", 1))
            if path.suffix.lower() not in (".md", ".html"):
                await self.send(error("share", "只能导出 .md 或 .html"))
                return True
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                await self.send(share_exported(path=str(path), count=count))
            except OSError as exc:
                await self.send(error("share", f"导出失败：{exc}"))
        else:
            return None
        return True
