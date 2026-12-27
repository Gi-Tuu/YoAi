"""Desktop IPC 协议 v1 的消息构造工具（与 docs/IPC-PROTOCOL.md 一一对应）。

纯数据层，不依赖 Qt / Tauri，可单测。
"""

from __future__ import annotations

import itertools
import json
from typing import Any, Iterator

PROTOCOL_VERSION = 1


class Seq:
    """每个 run 一个独立单调递增序号。"""

    def __init__(self) -> None:
        self._counters: dict[tuple[str, str], Iterator[int]] = {}

    def for_run(self, task_id: str, run_id: str) -> int:
        key = (task_id, run_id)
        if key not in self._counters:
            self._counters[key] = itertools.count()
        return next(self._counters[key])

    def reset_run(self, task_id: str, run_id: str) -> None:
        self._counters.pop((task_id, run_id), None)


def encode(msg: dict[str, Any]) -> str:
    """一条消息 → 一行 JSON（ensure_ascii=False，紧凑）。"""
    return json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n"


def ready(*, tools: list[str], sessions: list[dict[str, Any]],
          config: dict[str, Any], python: str) -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION, "type": "ready", "protocol": PROTOCOL_VERSION,
        "python": python, "tools": tools, "sessions": sessions, "config": config,
    }


def status(task_id: str, run_id: str, seq: int, state: str,
           detail: str = "") -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION, "type": "status", "task_id": task_id,
        "run_id": run_id, "seq": seq, "state": state, "detail": detail,
    }


def event(task_id: str, run_id: str, seq: int, name: str,
          data: dict[str, Any]) -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION, "type": "event", "task_id": task_id,
        "run_id": run_id, "seq": seq, "event": name, "data": data,
    }


def final(task_id: str, run_id: str, seq: int, text: str) -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION, "type": "final", "task_id": task_id,
        "run_id": run_id, "seq": seq, "text": text,
    }


def evidence_recorded(task_id: str, run_id: str, seq: int, *, evidence_id: str = "",
                      recorded: bool = True, error: str = "") -> dict[str, Any]:
    """证据落盘确认（v1 追加，`final` 之后、证据写完才推）。

    `final` 先发、证据随后旁路落盘，前端无从知道本轮是否计入证据；
    本消息在 `evidence_store.add` 成功后推 `recorded=true`（带 evidence_id），
    落盘失败推 `recorded=false`（带 error）。旧前端忽略即可（追加消息类型）。
    """
    return {
        "v": PROTOCOL_VERSION, "type": "evidence.recorded", "task_id": task_id,
        "run_id": run_id, "seq": seq, "evidence_id": evidence_id,
        "recorded": recorded, "error": error,
    }


def error(stage: str, message: str, *, task_id: str = "",
          run_id: str = "", seq: int = -1) -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION, "type": "error", "task_id": task_id,
        "run_id": run_id, "seq": seq, "stage": stage, "message": message,
    }


def approval_request(task_id: str, run_id: str, seq: int, tool: str,
                     question: str, detail: str = "") -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION, "type": "approval.request", "task_id": task_id,
        "run_id": run_id, "seq": seq, "tool": tool,
        "question": question, "detail": detail,
    }


# ---- v1 扩展（会话管理 / 通讯 / 星图）：旧消息全部不变，仅追加 ----

def snapshot(*, sessions: list[dict[str, Any]], current_id: str,
             history: list[dict[str, Any]], model: str,
             facts: dict[str, str], goals: list[dict[str, Any]],
             write_stats: dict[str, int], tools: list[str],
             thinking_log: list[dict[str, Any]] | None = None,
             projects: list[dict[str, Any]] | None = None,
             artifacts: list[dict[str, Any]] | None = None,
             changes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """会话全景状态：会话列表 + 当前历史 + 记忆侧栏数据 + 历史 thinking + 项目列表。"""
    return {
        "v": PROTOCOL_VERSION, "type": "snapshot",
        "sessions": sessions, "current_id": current_id,
        "history": history, "model": model,
        "facts": facts, "goals": goals,
        "write_stats": write_stats, "tools": tools,
        "thinking_log": thinking_log or [],
        "projects": projects or [],
        "artifacts": artifacts or [],
        "changes": changes or [],
    }


def file_changed(task_id: str, run_id: str, seq: int, *, record: dict[str, Any]) -> dict[str, Any]:
    """一次文件写操作完成（产物或改动），供前端实时追加卡片。"""
    return {
        "v": PROTOCOL_VERSION, "type": "file.changed",
        "task_id": task_id, "run_id": run_id, "seq": seq,
        "change": record,
    }


def chat_state(*, conversations: list[dict[str, Any]],
               external: list[dict[str, Any]],
               opened_target: str = "", hidden_builtin: int = 0) -> dict[str, Any]:
    """通讯页全景：会话（单聊+群）、外部智能体列表与隐藏内置数。"""
    payload: dict[str, Any] = {
        "v": PROTOCOL_VERSION, "type": "chat.state",
        "conversations": conversations, "external": external,
        "hidden_builtin": hidden_builtin,
    }
    if opened_target:
        payload["opened_target"] = opened_target
    return payload


def chat_ack(*, command: str, ok: bool, message: str, target: str = "") -> dict[str, Any]:
    """通讯页操作回执：成功可带提示，失败必须说明原因。"""
    return {
        "v": PROTOCOL_VERSION, "type": "chat.ack",
        "command": command, "ok": ok, "message": message, "target": target,
    }


def chat_msg(*, target: str, sender: str, name: str, content: str,
             own: bool, at: str = "", id: str = "", kind: str = "",
             task: dict[str, Any] | None = None,
             files: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """一条聊天消息（含 runtime 收到的 peer 回复，主动推送）。"""
    payload: dict[str, Any] = {
        "v": PROTOCOL_VERSION, "type": "chat.msg",
        "target": target, "sender": sender, "name": name,
        "content": content, "own": own, "at": at,
    }
    if id:
        payload["id"] = id
    if kind:
        payload["kind"] = kind
    if task:
        payload["task"] = task
    if files:
        payload["files"] = files
    return payload


def chat_msg_updated(*, target: str, id: str, task: dict[str, Any],
                     at: str = "") -> dict[str, Any]:
    """任务卡状态/产物更新：前端按消息 id 替换对应条目的 task。"""
    return {
        "v": PROTOCOL_VERSION, "type": "chat.msg.updated",
        "target": target, "id": id, "task": task, "at": at,
    }


def archive_state(*, nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """进化档案星图：节点列表（depth 已算好，前端只画）。"""
    return {
        "v": PROTOCOL_VERSION, "type": "archive.state", "nodes": nodes,
    }


def permission_state(*, level: str, description: str, default_level: str = "",
                     host_write: bool = False) -> dict[str, Any]:
    """当前权限档位（四档：full/smart/manual/readonly，readonly 为追加值）。

    default_level 是新会话默认档位（v1 追加字段，旧端可忽略）。
    host_write 是当前会话「放开写入」开关状态（按会话独立）。
    """
    msg: dict[str, Any] = {
        "v": PROTOCOL_VERSION, "type": "permission.state",
        "level": level, "description": description,
        "host_write": bool(host_write),
    }
    if default_level:
        msg["default_level"] = default_level
    return msg


# ---- v1 扩展（右侧工具面板：浏览器 / 查看文件）----

def browser_opened(*, url: str) -> dict[str, Any]:
    """系统浏览器已接受打开请求（内嵌 iframe 被站点拒绝时的兜底）。"""
    return {
        "v": PROTOCOL_VERSION, "type": "browser.opened", "url": url,
    }


def file_tree(*, root: str, label: str, path: str,
              entries: list[dict[str, Any]]) -> dict[str, Any]:
    """文件视图的一级目录内容；path 为相对根的路径，条目带 name/path/is_dir。"""
    return {
        "v": PROTOCOL_VERSION, "type": "file.tree",
        "root": root, "label": label, "path": path, "entries": entries,
    }


def file_content(*, root: str, path: str, content: str,
                 size: int, truncated: bool) -> dict[str, Any]:
    """文件文本预览；仅文本、有长度上限，不返回二进制。"""
    return {
        "v": PROTOCOL_VERSION, "type": "file.content",
        "root": root, "path": path, "content": content,
        "size": size, "truncated": truncated,
    }


# ---- v1 追加（附件 / 消息动作 / 分享）----

def attachment_ready(*, item: dict[str, Any]) -> dict[str, Any]:
    """附件已登记并抽取文本（失败时 content 为空并带 detail）。"""
    return {
        "v": PROTOCOL_VERSION, "type": "attachment.ready", "attachment": item,
    }


def message_updated(*, kind: str, index: int, detail: str = "") -> dict[str, Any]:
    """撤回 / 编辑 / 重新生成完成，前端应重新拉快照。"""
    return {
        "v": PROTOCOL_VERSION, "type": "message.updated",
        "kind": kind, "index": index, "detail": detail,
    }


def share_exported(*, path: str, count: int) -> dict[str, Any]:
    """会话/消息已导出到本地文件。"""
    return {
        "v": PROTOCOL_VERSION, "type": "share.exported",
        "path": path, "count": count,
    }


def evolution_report(*, report: dict[str, Any]) -> dict[str, Any]:
    """一次显式进化尝试的完整审计记录。"""
    return {
        "v": PROTOCOL_VERSION, "type": "evolution.report", "report": report,
    }


def trial_state(*, record: dict[str, Any]) -> dict[str, Any]:
    """R3.2：试用批次状态。"""
    return {"v": PROTOCOL_VERSION, "type": "trial.state", "trial": record}


def trial_report(*, report: dict[str, Any]) -> dict[str, Any]:
    """R3.2：试用硬门槛报告。"""
    return {"v": PROTOCOL_VERSION, "type": "trial.report", "report": report}


def approval_recorded(*, decision: dict[str, Any]) -> dict[str, Any]:
    """R3.2：人工批准/拒绝记录。"""
    return {"v": PROTOCOL_VERSION, "type": "approval.recorded", "decision": decision}


def rsi_rolled_back(*, decision: dict[str, Any]) -> dict[str, Any]:
    """R3.3：active 节点回归，已退役并回退父节点。"""
    return {"v": PROTOCOL_VERSION, "type": "rsi.rolled_back", "decision": decision}


def rsi_meta_state(*, status: dict[str, Any]) -> dict[str, Any]:
    """R4 元策略状态。"""
    return {"v": PROTOCOL_VERSION, "type": "rsi.meta.state", "status": status}


def rsi_meta_ack(*, message: str) -> dict[str, Any]:
    """R4 元策略提案/批准结果。"""
    return {"v": PROTOCOL_VERSION, "type": "rsi.meta.ack", "message": message}


def rsi_promoted(*, decision: dict[str, Any]) -> dict[str, Any]:
    """R3.1：自动晋升结果；至多 candidate→probation 或 →retired。"""
    return {
        "v": PROTOCOL_VERSION, "type": "rsi.promoted", "decision": decision,
    }


def rsi_validated(*, validation: dict[str, Any]) -> dict[str, Any]:
    """R2.2：候选隔离验证结论；本阶段不改变生命周期。"""
    return {
        "v": PROTOCOL_VERSION, "type": "rsi.validated", "validation": validation,
    }


def rsi_triggered(*, decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """RSI R2.1：shadow 触发结果；候选不进入路由、不晋升。"""
    return {
        "v": PROTOCOL_VERSION, "type": "rsi.triggered", "decisions": decisions,
    }


def skill_market_state(*, status: dict[str, Any]) -> dict[str, Any]:
    """本地 Skill 市场目录。"""
    return {"v": PROTOCOL_VERSION, "type": "skill.market.state", "status": status}


def skill_state(*, status: dict[str, Any]) -> dict[str, Any]:
    """技能包状态。"""
    return {"v": PROTOCOL_VERSION, "type": "skill.state", "status": status}


def skill_config(*, text: str) -> dict[str, Any]:
    """skills.json 原文。"""
    return {"v": PROTOCOL_VERSION, "type": "skill.config", "text": text}


def skill_ack(*, message: str) -> dict[str, Any]:
    """技能配置写入/重载完成。"""
    return {"v": PROTOCOL_VERSION, "type": "skill.ack", "message": message}


def skill_ct_result(*, result: dict[str, Any]) -> dict[str, Any]:
    """R5：远端 CT 校验/锚定结果（含 ok/reason/sha256/receipt_hash）。"""
    return {"v": PROTOCOL_VERSION, "type": "skill.ct.result", "result": result}


def mcp_state(*, status: dict[str, Any]) -> dict[str, Any]:
    """MCP server / tool 状态。"""
    return {"v": PROTOCOL_VERSION, "type": "mcp.state", "status": status}


def mcp_config(*, text: str) -> dict[str, Any]:
    """MCP servers.json 原文。"""
    return {"v": PROTOCOL_VERSION, "type": "mcp.config", "text": text}


def mcp_ack(*, message: str) -> dict[str, Any]:
    """MCP 配置写入/重载完成。"""
    return {"v": PROTOCOL_VERSION, "type": "mcp.ack", "message": message}


def search_config(*, config: dict[str, Any]) -> dict[str, Any]:
    """联网搜索配置（API Key 已脱敏）。"""
    return {"v": PROTOCOL_VERSION, "type": "search.config", "config": config}


def search_config_ack(*, message: str, config: dict[str, Any] | None = None,
                      test: dict[str, Any] | None = None) -> dict[str, Any]:
    """搜索配置保存/测试完成；config 为脱敏视图，test 为测试结果摘要。"""
    out: dict[str, Any] = {"v": PROTOCOL_VERSION, "type": "search.config_ack",
                           "message": message}
    if config is not None:
        out["config"] = config
    if test is not None:
        out["test"] = test
    return out


def model_config(*, config: dict[str, Any]) -> dict[str, Any]:
    """模型网关配置（api_key 已脱敏，只含后 4 位）。"""
    return {"v": PROTOCOL_VERSION, "type": "model.config", "config": config}


def model_config_ack(*, message: str, config: dict[str, Any] | None = None,
                     drill: dict[str, Any] | None = None,
                     fingerprint: dict[str, Any] | None = None,
                     fingerprint_schedule: dict[str, Any] | None = None) -> dict[str, Any]:
    """模型配置保存/测试/演练/指纹完成；config 为脱敏视图，drill 为回退演练结果，
    fingerprint 为模型指纹测量结果，fingerprint_schedule 为定时检测设置。"""
    out: dict[str, Any] = {"v": PROTOCOL_VERSION, "type": "model.config_ack", "message": message}
    if config is not None:
        out["config"] = config
    if drill is not None:
        out["drill"] = drill
    if fingerprint is not None:
        out["fingerprint"] = fingerprint
    if fingerprint_schedule is not None:
        out["fingerprint_schedule"] = fingerprint_schedule
    return out


def model_fingerprint_event(*, fingerprint: dict[str, Any], schedule: dict[str, Any],
                            alert: bool = False, trend: dict[str, Any] | None = None) -> dict[str, Any]:
    """后台定时指纹检测完成时主动推送；alert=true 表示失败或出现明显漂移。"""
    out: dict[str, Any] = {
        "v": PROTOCOL_VERSION,
        "type": "model.fingerprint_event",
        "fingerprint": fingerprint,
        "schedule": schedule,
        "alert": bool(alert),
    }
    if trend is not None:
        out["trend"] = trend
    return out


def boundary_state(*, report: dict[str, Any]) -> dict[str, Any]:
    """能力边界看板：按标签聚合的成功率、返工率与 Wilson 区间。"""
    return {
        "v": PROTOCOL_VERSION, "type": "boundary.state", "report": report,
    }


def feedback_recorded(*, signal: dict[str, Any]) -> dict[str, Any]:
    """用户动作已作为反馈信号落盘（R0：只采集，不触发进化）。"""
    return {
        "v": PROTOCOL_VERSION, "type": "feedback.recorded", "signal": signal,
    }


def usage_state(*, report: dict[str, Any]) -> dict[str, Any]:
    """运行观察与成本中心：本地 usage/audit 日志的聚合报告。"""
    return {
        "v": PROTOCOL_VERSION, "type": "usage.state", "report": report,
    }


def budget_policy(*, policy: dict[str, Any]) -> dict[str, Any]:
    """单次任务预算与防死循环策略回执（budget.policy_get / budget.policy_set）。"""
    return {
        "v": PROTOCOL_VERSION, "type": "budget.policy", "policy": policy,
    }


def computer_policy(*, policy: dict[str, Any]) -> dict[str, Any]:
    """电脑操控焦点/视觉模式策略回执（computer.policy_get / computer.policy_set）。"""
    return {
        "v": PROTOCOL_VERSION, "type": "computer.policy", "policy": policy,
    }


def budget_notice(task_id: str, run_id: str, *, used_tokens: int,
                  soft_limit: int) -> dict[str, Any]:
    """单轮累计 token 超参考预算的软提醒（仅前端展示，不带 seq、不进模型上下文）。"""
    return {
        "v": PROTOCOL_VERSION, "type": "budget.notice", "task_id": task_id,
        "run_id": run_id, "used_tokens": int(used_tokens), "soft_limit": int(soft_limit),
    }


def search_results(ticket: str, *, hits: list, files: list[str], partial: bool) -> dict[str, Any]:
    """本地检索结果只返回可见消息摘要和相对文件路径。"""
    return {"v": PROTOCOL_VERSION, "type": "search.results", "ticket": ticket,
            "hits": hits, "files": files, "partial": partial}
