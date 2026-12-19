"""ExternalPeer — 把 PeerAdapter 包装成 Channel 可容纳的 peer。

复用 AgentPeer 的接口形状（id / name / handle），但 handle 走外部适配器。
Channel 无需改动：对本地 peer 是 Core 循环，对外部 peer 是 CLI/协议调用。

外部适配器的 send 是同步阻塞调用（子进程 / HTTP），统一放进线程池执行，
避免一次慢调用卡死整个事件循环（其它会话、通道、审批全都会被拖住）。
"""

from __future__ import annotations

import asyncio
from typing import Any

from yoai.adapters.base import AdapterResult, PeerAdapter
from yoai.chat.models import Message


def build_peer_prompt(message: Message) -> str:
    """把普通消息或任务消息渲染成给外部智能体的提示词（任务附带截止时间与附件路径）。"""
    task = message.meta.get("task") if isinstance(message.meta, dict) else None
    if not isinstance(task, dict):
        return message.content
    lines: list[str] = []
    title = str(task.get("title") or "").strip()
    if title:
        lines.append(f"【任务】{title}")
    lines.append(str(message.content or "").strip())
    deadline = str(task.get("deadline") or "").strip()
    if deadline:
        lines.append(f"截止时间：{deadline}")
    files = [f for f in (task.get("files") or []) if isinstance(f, dict) and f.get("path")]
    if files:
        lines.append("附件（可直接读取以下本地路径）：")
        for item in files:
            size = item.get("size")
            suffix = f"，{size} 字节" if size not in (None, "") else ""
            lines.append(f"- {item['path']}（{item.get('name') or item['path']}{suffix}）")
    lines.append("完成后请直接回信说明结果；如生成了文件，请在回信时附带文件的本地路径（files 字段）。")
    return "\n".join(lines)


class ExternalPeer:
    """一个由 PeerAdapter 驱动的外部智能体节点。"""

    def __init__(self, peer_id: str, adapter: PeerAdapter) -> None:
        self.id = peer_id
        self.adapter = adapter

    @property
    def name(self) -> str:
        # 跟随适配器名称：外部智能体重命名后，会话标题与回复署名立即生效
        return self.adapter.name

    async def handle_result(self, message: Message, on_letter=None) -> AdapterResult:
        """执行一次外部投递并把原始 AdapterResult 交给调用方（任务状态/产物需要元数据）。"""
        task = message.meta.get("task") if isinstance(message.meta, dict) else None
        files = task.get("files") if isinstance(task, dict) else None
        prompt = build_peer_prompt(message)
        return await asyncio.to_thread(self.adapter.send, prompt, files, on_letter)

    async def handle(self, message: Message) -> str:
        """把消息交给外部智能体。

        L2：返回真实回答。
        L1：返回"需人工转发"的说明 + 投递文件路径（诚实，不伪造回答）。
        适配器异常已被 AdapterResult 吞掉，这里不再抛。
        """
        result = await self.handle_result(message)
        if result.ok and result.text:
            return result.text
        if result.meta.get("bridge"):
            # 传信桥：信件已投递但尚未等到回信，不是调用失败
            return f"[已投递] {result.detail}"
        if result.level == "L1":
            return f"[需人工转发] {result.detail}"
        if result.level == "L0":
            return f"[未接入] {result.detail}"
        return f"[调用失败] {result.detail}"

    def describe(self) -> dict[str, Any]:
        d = self.adapter.describe()
        d.update({"id": self.id, "peer_type": "external"})
        return d