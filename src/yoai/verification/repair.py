"""验收失败后的自动返工追问（runtime 用）。

和 ``unverified_claim`` 是一对：
- ``unverified_claim`` 管「模型说做完了，但其实没调工具」；
- 这里管「模型调了工具，但自动验收有硬证据表明目标没达成」
  （Core 在 DONE 事件上附带的 ``verification.status == "verified_failure"``）。

为什么不直接让 Core 在循环里重试：
- 验收是任务级旁路，拿不到"返工后再验收"的状态机；
- 宿主 runtime 已经有一套「一轮跑完后追问一次、最后只发一条 final」的收尾
  逻辑（claim guard），复用同一模式风险最低；
- 只对 ``verified_failure`` 触发：``partial`` / ``unknown`` 可能是副作用未知，
  盲目重试有重复执行写操作的风险；``verified_failure`` 来自明确失败的工具收据
  （或只读工具抛错），重试前也让模型先检查当前状态，避免重复副作用。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_MAX_REASON_CHARS = 500
_MAX_EVIDENCE_ITEMS = 4


def should_repair(verification: Mapping[str, Any] | None) -> bool:
    """是否需要带着验收失败原因返工一次。"""
    if not isinstance(verification, Mapping):
        return False
    return str(verification.get("status") or "") == "verified_failure"


def _failed_evidence_lines(verification: Mapping[str, Any]) -> list[str]:
    evidence = verification.get("evidence")
    if not isinstance(evidence, (list, tuple)):
        return []
    lines: list[str] = []
    for item in evidence:
        if not isinstance(item, Mapping):
            continue
        ok = item.get("ok")
        detail = item.get("detail") if isinstance(item.get("detail"), Mapping) else {}
        status = str(detail.get("status") or "").lower()
        if ok is True and status not in {"failed", "error", "unknown"}:
            continue
        summary = str(item.get("summary") or "").strip()
        if not summary:
            continue
        tool = str(detail.get("tool") or "").strip()
        prefix = f"{tool}：" if tool else ""
        lines.append(f"- {prefix}{summary}")
        if len(lines) >= _MAX_EVIDENCE_ITEMS:
            break
    return lines


def repair_prompt(verification: Mapping[str, Any] | None) -> str:
    """生成返工追问：给出失败原因与失败收据，要求先核查再修复。"""
    data = verification if isinstance(verification, Mapping) else {}
    reason = str(data.get("reason") or "").strip()[:_MAX_REASON_CHARS]
    if not reason:
        reason = "工具执行记录显示目标未达成"
    failed = _failed_evidence_lines(data)
    lines = [
        "上一轮任务已经结束，但自动验收发现目标可能没有达成：",
        reason,
    ]
    if failed:
        lines.append("失败的工具记录：")
        lines.extend(failed)
    lines.append(
        "请先检查当前真实状态，再针对失败原因修复并真正执行所需操作；"
        "如果确实无法完成，或失败并不影响最终目标，请如实说明原因和当前状态，"
        "不要谎称已经完成。"
    )
    return "\n".join(lines)