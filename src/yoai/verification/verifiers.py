"""YoAi 真实 OutcomeVerifier · 让任务验收不再只看 status。

设计单精神：工具调用成功 ≠ 副作用状态 ≠ 可观察结果 ≠ 目标达成。
Core 的默认行为是"无 verifier 则不验收"（not_verifiable 都不给），
这里提供真正基于证据的验收器：

1. ReceiptVerifier：基于 Core 收集的 TOOL_RESULT 收据（kind=receipt）判定工具层面成败。
2. StateAssertionVerifier：注入断言函数（如查 PersonalContext 真实状态），
   验证"记住 X=Y"这类任务的**副作用状态**——这正是 status=ok 无法证明的。
3. build_default_verifier：组合两者（复用 Core 的 CompositeVerifier，最坏情况优先）。

诚实原则：
- 没有证据就 not_verifiable，不假装成功；
- verifier 异常由 Core 的 verify_run 兜底降级，这里也不吞意外；
- 断言只看真实状态，不问模型"你觉得成功了吗"。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from yai_core.types import Evidence, VerificationResult

from yoai.bootstrap import READONLY_ALLOWED

# 目标语义 → 断言提取：从中文目标里识别"记住/记下 X 是 Y"这类可硬验证的目标
_REMEMBER_WORDS = ("记住", "记下", "记录", "保存", "牢记")


class ReceiptVerifier:
    """基于执行收据的验收器（工具层面）。

    - 任一 receipt.status=failed → verified_failure；
    - 只读工具的 unknown 收据 → verified_failure（2026-12-12）：Core 对 handler
      抛错一律记 unknown（防「副作用可能已发生、不可盲目重试」），但只读工具
      没有副作用可发生，抛错即确定失败。写工具的 unknown 仍保守按 partial/unknown；
      只读表与 readonly 权限档位共用 `READONLY_ALLOWED` 一份名单。MCP/技能等表外工具
      不在此列，仍保守处理；
    - 全部 receipt succeeded → verified_success；
    - 有 unknown → partial；
    - 无 receipt 证据 → not_verifiable（不假装验收过）。

    长期记忆门控（2026-12-09）：本轮被门控拦下的记忆写入，在 Core 里是 handler 之前的拒绝，
    收据为 ``not_started``、没有副作用。它既不是"工具执行成功"，也不是"任务失败"，
    所以从收据里剔除：剩下别的工具就按别的工具判（不把整轮虚报成记忆写入成功），
    什么都不剩就是 not_verifiable。``blocked_tools`` 由宿主注入，返回本轮被拦的工具名。
    """

    def __init__(self, blocked_tools: Callable[[], Sequence[str]] | None = None) -> None:
        self.blocked_tools = blocked_tools

    def _drop_gate_blocked(self, receipts: list[Evidence]) -> tuple[list[Evidence], int]:
        if self.blocked_tools is None:
            return receipts, 0
        try:
            pending: dict[str, int] = {}
            for name in self.blocked_tools() or ():
                pending[str(name)] = pending.get(str(name), 0) + 1
        except Exception:  # noqa: BLE001 - 取不到门控记录就按旧规则判，不吞成成功
            return receipts, 0
        kept: list[Evidence] = []
        dropped = 0
        for e in receipts:
            detail = getattr(e, "detail", None) or {}
            tool = str(detail.get("tool", ""))
            if detail.get("status") == "not_started" and pending.get(tool, 0) > 0:
                pending[tool] -= 1
                dropped += 1
                continue
            kept.append(e)
        return kept, dropped

    async def verify(
        self,
        goal: str,
        *,
        evidence: Sequence[Evidence] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> VerificationResult:
        receipts = [e for e in evidence if getattr(e, "kind", "") == "receipt"]
        receipts, gated = self._drop_gate_blocked(receipts)
        if not receipts:
            return VerificationResult(
                status="not_verifiable", goal=goal,
                reason=(f"{gated} 次长期记忆写入被门控拦下、未落盘，不算成功也不算失败"
                        if gated else "无执行收据证据，工具层面无法验收"),
            )
        oks = [bool(getattr(e, "ok", False)) for e in receipts if getattr(e, "ok", None) is not None]
        unknowns = [e for e in receipts if getattr(e, "ok", None) is None]
        reasons = "; ".join(str(getattr(e, "summary", "")) for e in receipts[:5])
        # 只读工具的 unknown = handler 已跑且报错；只读无副作用，按确定失败计，
        # 不再被当成「无法判定」稀释掉（not_started 是没跑起来，不在此列）。
        read_failures = [
            e for e in unknowns
            if str((getattr(e, "detail", None) or {}).get("status", "")) == "unknown"
            and str((getattr(e, "detail", None) or {}).get("tool", "")) in READONLY_ALLOWED
        ]
        if read_failures or (oks and not all(oks)):
            return VerificationResult(
                status="verified_failure", goal=goal, confidence=0.9,
                reason=f"存在失败的工具收据：{reasons}" + (
                    f"（其中只读工具 unknown 按失败计：{len(read_failures)} 次）" if read_failures else ""),
                evidence=tuple(receipts),
            )
        if unknowns and oks:
            return VerificationResult(
                status="partial", goal=goal, confidence=0.6,
                reason=f"部分工具结果未知：{reasons}", evidence=tuple(receipts),
            )
        if unknowns:
            return VerificationResult(
                status="unknown", goal=goal, confidence=0.3,
                reason=f"工具收据均为未知状态：{reasons}", evidence=tuple(receipts),
            )
        note = f"（另有 {gated} 次长期记忆写入被门控拦下、未落盘，不计入）" if gated else ""
        return VerificationResult(
            status="verified_success", goal=goal, confidence=0.85,
            reason=f"全部工具收据成功：{reasons}{note}", evidence=tuple(receipts),
        )


# 断言函数：(goal, evidence, metadata) -> (status, reason, confidence)
AssertionFn = Callable[[str, Sequence[Evidence], Mapping[str, Any]], tuple[str, str, float]]


class StateAssertionVerifier:
    """基于真实状态断言的验收器（副作用层面）。

    注入的 assertion 函数必须查询真实状态（如 context.recall），
    不能是模型自评。无断言或无证据 → not_verifiable。
    """

    def __init__(self, assertion: AssertionFn | None = None, *, name: str = "state") -> None:
        self.assertion = assertion
        self.name = name

    async def verify(
        self,
        goal: str,
        *,
        evidence: Sequence[Evidence] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> VerificationResult:
        if self.assertion is None:
            return VerificationResult(
                status="not_verifiable", goal=goal,
                reason=f"验收器 {self.name} 未注入状态断言函数",
            )
        try:
            status, reason, confidence = self.assertion(goal, evidence, metadata or {})
        except Exception as exc:  # noqa: BLE001 - 交给 verify_run 的兜底也行，这里写清原因
            return VerificationResult(
                status="not_verifiable", goal=goal,
                reason=f"状态断言异常：{type(exc).__name__}: {exc}",
            )
        if status not in ("verified_success", "verified_failure", "partial", "unknown", "not_verifiable"):
            return VerificationResult(
                status="not_verifiable", goal=goal,
                reason=f"状态断言返回非法状态：{status!r}",
            )
        return VerificationResult(
            status=status, goal=goal,
            confidence=max(0.0, min(1.0, float(confidence))),
            reason=reason, evidence=tuple(
                e for e in evidence if getattr(e, "kind", "") in ("state", "receipt")
            ),
        )


class SkipUndecidedComposite:
    """组合多个验收器：**不适用（not_verifiable）的那一个不参与合并**（2026-11-27）。

    为什么不用 Core 的 CompositeVerifier：它把"收据全部成功 + 记忆断言不适用"合成 ``partial``，
    真实数据里 44 条 partial 有 38 条工具全成功——"记住我偏好深色主题"这类句子没有
    "X 是 Y"，记忆断言抽不出值，只能说不适用，结果整条任务被记成没完成。

    合并规则（最坏优先，跳过不适用的；参照 pytest 的 skipped 不算失败）：
    - 全部不适用 → not_verifiable
    - 任一 verified_failure → verified_failure
    - 其余全部 verified_success → verified_success
    - 有成功也有 partial / unknown → partial；只剩 unknown → unknown
    子验收器抛异常 → 视为不适用并写明原因（不吞成成功）。
    """

    def __init__(self, verifiers: Sequence[Any]) -> None:
        self.verifiers = list(verifiers)

    async def verify(
        self,
        goal: str,
        *,
        evidence: Sequence[Evidence] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> VerificationResult:
        results: list[VerificationResult] = []
        for verifier in self.verifiers:
            try:
                result = await verifier.verify(goal, evidence=evidence, metadata=metadata)
            except Exception as exc:  # noqa: BLE001 - 单个验收器坏了不能拖垮整条验收
                result = VerificationResult(
                    status="not_verifiable", goal=goal,
                    reason=f"{type(verifier).__name__} 异常：{type(exc).__name__}: {exc}",
                )
            results.append(result)

        decided = [r for r in results if r.status != "not_verifiable"]
        skipped = [r for r in results if r.status == "not_verifiable"]
        merged_evidence: list[Any] = []
        for r in decided:
            for item in (getattr(r, "evidence", ()) or ()):
                if item not in merged_evidence:
                    merged_evidence.append(item)

        if not decided:
            return VerificationResult(
                status="not_verifiable", goal=goal,
                reason="所有验收器均不可判定" + _skip_note(skipped),
            )

        statuses = [r.status for r in decided]
        if "verified_failure" in statuses:
            picked = [r for r in decided if r.status == "verified_failure"]
            status, confidence = "verified_failure", max(r.confidence for r in picked)
        elif all(s == "verified_success" for s in statuses):
            picked = decided
            status, confidence = "verified_success", min(r.confidence for r in picked)
        elif any(s in ("verified_success", "partial") for s in statuses):
            picked = decided
            status, confidence = "partial", min(r.confidence for r in picked)
        else:
            picked = decided
            status, confidence = "unknown", min(r.confidence for r in picked)

        reason = "；".join(r.reason for r in picked if r.reason) + _skip_note(skipped)
        return VerificationResult(
            status=status, goal=goal, confidence=confidence,
            reason=reason, evidence=tuple(merged_evidence),
        )


def _skip_note(skipped: Sequence[VerificationResult]) -> str:
    if not skipped:
        return ""
    reasons = "；".join(r.reason for r in skipped if r.reason)
    return f"（{len(skipped)} 个验收器不适用：{reasons}）" if reasons else f"（{len(skipped)} 个验收器不适用）"


def build_default_verifier(assertion: AssertionFn | None = None, *, memory_gate: Any = None):
    """组合收据验收 + 状态断言（最坏情况优先，不适用的不参与合并）。

    无断言时只装收据验收器；全部不适用时结果为 not_verifiable（诚实）。
    ``memory_gate``（可选）：长期记忆门控，提供 ``blocked_tools()``，见 ReceiptVerifier。
    """
    blocked = getattr(memory_gate, "blocked_tools", None) if memory_gate is not None else None
    verifiers: list[Any] = [ReceiptVerifier(blocked if callable(blocked) else None)]
    if assertion is not None:
        verifiers.append(StateAssertionVerifier(assertion))
    return SkipUndecidedComposite(verifiers)
