"""Desktop runtime 知识库状态、自动沉淀与知识命令。

本文件由 ``yoai_runtime.py`` 按职责拆出，保持原有 Runtime 方法语义不变。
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


class RuntimeKnowledgeMixin:
    async def _push_knowledge_state(self, scope: str | None = None,
                                    extra: dict[str, Any] | None = None) -> None:
        store = getattr(self, "knowledge", None)
        if store is None:
            await self.send({"v": PROTOCOL_VERSION, "type": "knowledge.state",
                             "scope": "", "projects": [], "entries": [], "edges": [],
                             "candidates": [],
                             "graph": {"nodes": [], "edges": []},
                             "stats": {"entries": 0, "shown": 0, "edges": 0, "tags": 0,
                                       "candidates": 0},
                             "error": "知识库模块未加载"})
            return
        snap = store.snapshot(scope=scope or None)
        ctx = getattr(getattr(self, "agent", None), "context", None)
        if scope in ("global", None, "") and hasattr(ctx, "_sync_lock"):
            snap["personal"] = store.fact_preview(ctx)
        payload: dict[str, Any] = {"v": PROTOCOL_VERSION, "type": "knowledge.state",
                                   "scope": scope or "",
                                   "projects": [{"id": p.get("id", ""), "name": p.get("name", "")}
                                                for p in (self.projects.to_list()
                                                          if self.projects is not None else [])]}
        payload.update(snap)
        if extra:
            payload.update(extra)
        await self.send(payload)

    async def _capture_knowledge_after_run(self, user_input: str, final_text: str,
                                          session_id: str = "", run_id: str = "",
                                          kb_before: set[str] | None = None) -> None:
        """对话结束后的自动沉淀：明确"记住"直接入库，启发式候选进待确认收件箱。

        失败只记日志，不影响对话；定时任务会话与已调用 kb_remember 的轮次跳过。
        """
        store = getattr(self, "knowledge", None)
        if store is None:
            return
        try:
            if self.scheduler is not None and self.scheduler.is_session(session_id):
                return
            if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(session_id):
                return
            scope = "global"
            if self.sessions is not None and session_id:
                sess = self.sessions.get(session_id)
                if (sess is not None and getattr(sess, "mode", "chat") == "project"
                        and getattr(sess, "project_id", "")):
                    scope = str(sess.project_id)
            if run_id and "kb_remember" in (getattr(self, "_run_tools", {}) or {}).get(run_id, []):
                if kb_before is not None:
                    fresh = [e for e in store.list_entries(scope=scope)
                             if e["id"] not in kb_before and e.get("source") == "agent"]
                    if fresh:
                        await self.send({"v": PROTOCOL_VERSION, "type": "knowledge.changed",
                                         "scope": scope, "session_id": session_id, "run_id": run_id,
                                         "entry_ids": [e["id"] for e in fresh],
                                         "saved": [e["title"] for e in fresh], "pending": []})
                return
            entry_ids = []
            from yoai.knowledge_capture import extract_candidates
            candidates = extract_candidates(user_input, final_text, scope=scope)
            saved: list[str] = []
            pending: list[str] = []
            for cand in candidates[:3]:
                result = store.capture(cand)
                action = result.get("action")
                if action in ("saved", "updated", "merged"):
                    entry_ids.append(result["entry"].get("id", ""))
                    saved.append(str(result["entry"].get("title", "")))
                elif action == "pending":
                    update = result.get("candidate", {}).get("title", "")
                    if update not in pending:
                        pending.append(str(update))
            if not saved and not pending:
                return
            parts: list[str] = []
            if saved:
                parts.append(f"已自动记入知识库：{saved[0]}"
                             + (f" 等 {len(saved)} 条" if len(saved) > 1 else ""))
            if pending:
                parts.append(f"有 {len(pending)} 条知识候选待确认")
            await self.send({"v": PROTOCOL_VERSION, "type": "knowledge.changed",
                             "entry_ids": entry_ids, "session_id": session_id, "run_id": run_id,
                             "scope": scope, "saved": saved, "pending": pending,
                             "message": "；".join(parts)})
        except Exception as exc:  # noqa: BLE001
            _log(f"knowledge auto capture failed: {exc}")

    async def _handle_knowledge(self, typ: str, cmd: dict[str, Any]) -> None:
        """项目记忆 / 个人知识库：查询、增删改、关系维护、导入、收件箱与个人事实回填。"""
        from yoai.knowledge import KnowledgeError
        store = getattr(self, "knowledge", None)
        if store is None:
            await self.send(error("knowledge", "知识库模块未加载"))
            return
        raw_scope = str(cmd.get("scope", "") or "").strip()
        scope = raw_scope or None
        ack: dict[str, Any] = {"ok": True, "command": typ}
        try:
            if typ == "knowledge.state":
                await self._push_knowledge_state(scope)
                return
            if typ == "knowledge.revise":
                ctx = getattr(getattr(self, "agent", None), "context", None)
                ack["id"] = store.revise(cmd, ctx if hasattr(ctx, "_sync_lock") else None)
                ack["message"] = ("已同步个人事实与知识库" if cmd.get("facts") else "记忆已更新")
                if cmd.get("action") == "forget":
                    ack.update(command="knowledge.delete", message="已删除知识条目及勾选的个人事实")
            elif typ == "knowledge.add":
                links = cmd.get("links") or []
                if isinstance(links, str):
                    links = [s.strip() for s in links.replace("，", ",").split(",") if s.strip()]
                res = store.merge_or_add(
                    str(cmd.get("title", "")), str(cmd.get("content", "")),
                    kind=str(cmd.get("kind", "note") or "note"),
                    tags=cmd.get("tags", ""), scope=scope or "global",
                    source="user", importance=cmd.get("importance", 3),
                    pinned=bool(cmd.get("pinned", False)), links=list(links),
                    reason="手动合并")
                entry = res["entry"]
                ack["id"] = entry["id"]
                ack["created"] = res.get("action") == "saved"
                ack["action"] = res.get("action")
                if res.get("action") == "saved":
                    ack["message"] = f"已保存「{entry['title']}」"
                elif res.get("action") == "updated":
                    ack["message"] = f"已更新已有条目「{entry['title']}」"
                elif res.get("action") == "merged":
                    ack["message"] = f"已合并到已有条目「{entry['title']}」"
                else:
                    ack["message"] = f"「{entry['title']}」已存在，无需重复保存"
            elif typ == "knowledge.update":
                eid = str(cmd.get("id", ""))
                entry = store.update(
                    eid,
                    title=cmd.get("title") if "title" in cmd else None,
                    content=cmd.get("content") if "content" in cmd else None,
                    kind=cmd.get("kind") if "kind" in cmd else None,
                    tags=cmd.get("tags") if "tags" in cmd else None,
                    importance=cmd.get("importance") if "importance" in cmd else None,
                    pinned=bool(cmd.get("pinned")) if "pinned" in cmd else None)
                ack["id"] = entry["id"]
                ack["message"] = f"已更新「{entry['title']}」"
            elif typ == "knowledge.delete":
                eid = str(cmd.get("id", ""))
                if not store.delete(eid):
                    raise KnowledgeError("条目不存在或已被删除")
                ack["id"] = eid
                ack["message"] = "已删除条目及其关系"
            elif typ == "knowledge.link":
                edge = store.link(str(cmd.get("source", "")), str(cmd.get("target", "")),
                                  str(cmd.get("relation", "related") or "related"),
                                  float(cmd.get("weight", 1.0) or 1.0))
                ack["edge_id"] = edge["id"]
                ack["message"] = "已建立关系"
            elif typ == "knowledge.unlink":
                removed = store.unlink(str(cmd.get("edge_id", "")),
                                       source=str(cmd.get("source", "")),
                                       target=str(cmd.get("target", "")))
                ack["removed"] = removed
                ack["message"] = "已删除关系" if removed else "关系不存在"
            elif typ == "knowledge.import":
                text = str(cmd.get("text", "") or "").replace("\r\n", "\n").strip()
                if not text:
                    raise KnowledgeError("导入内容不能为空")
                tags = cmd.get("tags", "")
                kind = str(cmd.get("kind", "note") or "note")
                target_scope = scope or "global"
                chunks: list[tuple[str, str]] = []
                lines = text.split("\n")
                if any(re.match(r"^#{1,3}\s+\S", ln) for ln in lines):
                    cur_title, cur_body = "", []
                    for ln in lines:
                        m = re.match(r"^#{1,3}\s+(.+)$", ln.strip())
                        if m:
                            if cur_title or cur_body:
                                chunks.append((cur_title or _first_line(cur_body), "\n".join(cur_body).strip()))
                            cur_title, cur_body = m.group(1).strip(), []
                        else:
                            cur_body.append(ln)
                    if cur_title or cur_body:
                        chunks.append((cur_title or _first_line(cur_body), "\n".join(cur_body).strip()))
                else:
                    for para in re.split(r"\n\s*\n", text):
                        para = para.strip()
                        if para:
                            chunks.append((_first_line(para.split("\n"))[:60], para))
                created: list[str] = []
                updated: list[str] = []
                for title, body in [(t, b) for t, b in chunks if t.strip()][:200]:
                    try:
                        clean_title, clean_body = title.strip(), body.strip()
                        res = store.merge_or_add(
                            clean_title, clean_body, kind=kind, tags=tags,
                            scope=target_scope, source="import",
                            importance=cmd.get("importance", 3), reason="导入合并")
                        action = res.get("action")
                        eid = res["entry"]["id"]
                        if action == "saved":
                            created.append(eid)
                        elif action in ("updated", "merged"):
                            updated.append(eid)
                    except KnowledgeError:
                        continue
                if not created and not updated:
                    if chunks:
                        raise KnowledgeError("这些内容已经导入过，没有新增或更新条目")
                    raise KnowledgeError("没有可导入的内容")
                ack["imported"] = len(created)
                ack["updated"] = len(updated)
                ack["ids"] = created + updated
                message = f"已导入 {len(created)} 条知识"
                if updated:
                    message += f"，更新 {len(updated)} 条已有知识"
                ack["message"] = message
            elif typ == "knowledge.inbox_accept":
                cid = str(cmd.get("id", ""))
                res = store.accept_candidate(cid)
                if res is None:
                    raise KnowledgeError("候选不存在或已被处理")
                entry = res["entry"]
                ack["id"] = entry["id"]
                ack["created"] = bool(res.get("created"))
                ack["updated"] = bool(res.get("updated"))
                ack["message"] = (f"已保留「{entry['title']}」到知识库" if res.get("created")
                                  else (f"已更新已有条目「{entry['title']}」" if res.get("updated")
                                        else f"「{entry['title']}」已存在，已合并处理"))
            elif typ == "knowledge.inbox_dismiss":
                cid = str(cmd.get("id", ""))
                if not store.dismiss_candidate(cid):
                    raise KnowledgeError("候选不存在或已被处理")
                ack["id"] = cid
                ack["message"] = "已丢弃该候选"
            elif typ == "knowledge.inbox_accept_all":
                result = store.accept_all_candidates(scope)
                ack["accepted"] = result["accepted"]
                ack["created"] = result["created"]
                ack["merged"] = result["merged"]
                if result["accepted"]:
                    msg = f"已保留 {result['accepted']} 条候选"
                    if result["merged"]:
                        msg += f"（其中 {result['merged']} 条与已有条目合并）"
                else:
                    msg = "没有待确认的候选"
                ack["message"] = msg
            elif typ == "knowledge.backfill_facts":
                facts: dict[str, Any] = {}
                try:
                    agent = getattr(self, "agent", None)
                    ctx = getattr(agent, "context", None) if agent is not None else None
                    if ctx is not None:
                        facts = dict(ctx.list_all() or {})
                except Exception as exc:  # noqa: BLE001
                    _log(f"personal facts load failed: {exc}")
                if not facts:
                    ack["imported"] = 0
                    ack["skipped"] = 0
                    ack["message"] = "还没有可回填的个人事实"
                else:
                    result = store.import_personal_facts(facts, scope=scope or "global")
                    ack["imported"] = result["imported"]
                    ack["updated"] = result.get("updated", 0)
                    ack["skipped"] = result["skipped"]
                    ack["ids"] = result["ids"]
                    if result["imported"] or ack["updated"]:
                        parts = []
                        if result["imported"]:
                            parts.append(f"回填 {result['imported']} 条")
                        if ack["updated"]:
                            parts.append(f"更新 {ack['updated']} 条已有事实")
                        msg = "已从个人事实" + "，".join(parts)
                        if result["skipped"]:
                            msg += f"（跳过 {result['skipped']} 条未变化/空值）"
                    else:
                        msg = f"个人事实已全部在知识库中（跳过 {result['skipped']} 条）"
                    ack["message"] = msg
            else:
                await self.send(error("knowledge", f"unknown knowledge command: {typ}"))
                return
        except (KnowledgeError, ValueError) as exc:
            await self.send(error("knowledge", str(exc)))
            await self._push_knowledge_state(scope)
            return
        except Exception as exc:  # noqa: BLE001
            _log(f"knowledge command failed: {exc}")
            await self.send(error("knowledge", f"操作失败：{exc}"))
            return
        await self.send({"v": PROTOCOL_VERSION, "type": "knowledge.ack", **ack})
        await self._push_knowledge_state(scope)
        if typ == "knowledge.revise" and cmd.get("facts"):
            await self._push_snapshot()
