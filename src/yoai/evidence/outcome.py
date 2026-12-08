"""一条执行证据算"成功 / 失败 / 无法判定"——看板、评测、试用、回滚共用这一个口径。

背景（2026-11-27 用真实数据查出来的）：`dist/output` 的 78 条证据里**一条成功都没有**。
原因不是任务都失败了，而是两处口径：

1. 组合验收器把"工具全部成功 + 记忆断言不适用"合成了 ``partial``（44 条，其中 38 条工具全成功）；
2. 统计时只认 ``verified_success``，于是 ``partial`` 和 30 条纯聊天的 ``not_verifiable`` 全算成了失败。

结果 RSI 等于是盲的：成功率恒为 0，"薄弱"无从判断，试用也比不出好坏。

新口径（参照 pytest：前提不满足、没法执行的用例记为 skipped，单独统计、不算失败）：

| 证据 | 结果 |
|---|---|
| 执行报错（status=error） | 失败 |
| 验收 verified_success | 成功 |
| 验收 verified_failure / partial / unknown | 失败（有证据表明没完全达成，保守处理） |
| 验收 not_verifiable，且没有错误 | **无法判定**：不进分母，既不算成功也不算失败 |
| 没有验收结果 | 没有错误算成功，有错误算失败（与旧口径一致） |
"""

from __future__ import annotations

from typing import Any, Iterable

SUCCESS = "success"
FAILURE = "failure"
UNDECIDED = "undecided"


def outcome(evidence: Any) -> str:
    """接受 ExecutionEvidence 或同字段的 dict。"""
    get = evidence.get if isinstance(evidence, dict) else (lambda k, d=None: getattr(evidence, k, d))
    errors = get("errors") or ()
    if get("status") == "error":
        return FAILURE
    verification = get("verification") or {}
    if not verification:
        return FAILURE if errors else SUCCESS
    status = verification.get("status")
    if status == "verified_success":
        return SUCCESS
    if status == "not_verifiable":
        return FAILURE if errors else UNDECIDED
    return FAILURE


def tally(items: Iterable[Any]) -> tuple[int, int, int]:
    """返回 (成功数, 可判定数, 无法判定数)。成功率 = 成功数 / 可判定数。"""
    success = decided = undecided = 0
    for item in items:
        result = outcome(item)
        if result == UNDECIDED:
            undecided += 1
            continue
        decided += 1
        if result == SUCCESS:
            success += 1
    return success, decided, undecided
